from __future__ import annotations

import importlib
import os
import sys
import subprocess
import re
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
import soundfile as sf
import torch

from src.domain.models import AppConfig
from src.services.audio_service import AudioService
from src.utils.process_utils import run_hidden


class EnhancementService:
    def __init__(self, config: AppConfig, audio_service: AudioService) -> None:
        self.config = config
        self.audio_service = audio_service
        self._ffmpeg_supports_arnndn: Optional[bool] = None
        self._ffmpeg_supports_afftdn: Optional[bool] = None
        self._ffmpeg_supports_anlmdn: Optional[bool] = None
        self._df_runtime: Optional[dict] = None
        self._fallback_stdout = None
        self._fallback_stderr = None
        self._dll_directory_handles: list[Any] = []
        self._dll_search_path_prepared = False

    @staticmethod
    def engine_display_name(engine: str) -> str:
        return {
            "rnnoise": "轻量降噪",
            "deepfilternet": "DeepFilterNet",
        }.get(engine, engine)

    def get_engine_status(self, engine: str) -> tuple[bool, str]:
        if engine == "rnnoise":
            return self._status_rnnoise()
        if engine == "deepfilternet":
            return self._status_deepfilternet()
        return False, f"不支持的增强引擎：{engine}"

    def enhance(self, input_path: Path, output_path: Path, engine: str) -> None:
        if engine == "rnnoise":
            self._enhance_with_rnnoise(input_path, output_path)
            return
        if engine == "deepfilternet":
            self._enhance_with_deepfilternet(input_path, output_path)
            return
        raise RuntimeError(f"不支持的增强引擎：{engine}")

    def _status_rnnoise(self) -> tuple[bool, str]:
        ffmpeg_path = self.config.ffmpeg_path
        if not ffmpeg_path or not ffmpeg_path.exists():
            return False, "未找到 ffmpeg，可执行文件不存在"
        if self.config.rnnoise_model_path and self.config.rnnoise_model_path.exists() and self._ffmpeg_has_arnndn():
            return True, "可用（RNNoise 模型）"
        if self._ffmpeg_has_afftdn() or self._ffmpeg_has_anlmdn():
            return True, "可用（FFmpeg 轻量兼容模式）"
        if self.config.rnnoise_model_path and self.config.rnnoise_model_path.exists():
            return False, "当前 ffmpeg 不支持可用的降噪滤镜"
        return False, "当前 ffmpeg 不支持可用的轻量降噪滤镜，且未提供 RNNoise 模型"

    def _status_deepfilternet(self) -> tuple[bool, str]:
        try:
            self._load_deepfilter_runtime()
        except Exception as exc:
            return False, str(exc)
        return True, "可用"

    def _ffmpeg_has_arnndn(self) -> bool:
        if self._ffmpeg_supports_arnndn is None:
            self._probe_ffmpeg_filters()
        return bool(self._ffmpeg_supports_arnndn)

    def _ffmpeg_has_afftdn(self) -> bool:
        if self._ffmpeg_supports_afftdn is None:
            self._probe_ffmpeg_filters()
        return bool(self._ffmpeg_supports_afftdn)

    def _ffmpeg_has_anlmdn(self) -> bool:
        if self._ffmpeg_supports_anlmdn is None:
            self._probe_ffmpeg_filters()
        return bool(self._ffmpeg_supports_anlmdn)

    def _probe_ffmpeg_filters(self) -> None:
        if (
            self._ffmpeg_supports_arnndn is not None
            and self._ffmpeg_supports_afftdn is not None
            and self._ffmpeg_supports_anlmdn is not None
        ):
            return

        ffmpeg_path = self.config.ffmpeg_path
        if not ffmpeg_path or not ffmpeg_path.exists():
            self._ffmpeg_supports_arnndn = False
            self._ffmpeg_supports_afftdn = False
            self._ffmpeg_supports_anlmdn = False
            return

        command = [str(ffmpeg_path), "-hide_banner", "-filters"]
        try:
            result = run_hidden(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                check=True,
            )
            text_blob = f"{result.stdout}\n{result.stderr}".lower()
            self._ffmpeg_supports_arnndn = re.search(r"\barnndn\b", text_blob) is not None
            self._ffmpeg_supports_afftdn = re.search(r"\bafftdn\b", text_blob) is not None
            self._ffmpeg_supports_anlmdn = re.search(r"\banlmdn\b", text_blob) is not None
        except Exception:
            self._ffmpeg_supports_arnndn = False
            self._ffmpeg_supports_afftdn = False
            self._ffmpeg_supports_anlmdn = False

    def _enhance_with_rnnoise(self, input_path: Path, output_path: Path) -> None:
        ok, reason = self._status_rnnoise()
        if not ok:
            raise RuntimeError(f"轻量降噪不可用：{reason}")

        ffmpeg_path = self.config.ffmpeg_path
        assert ffmpeg_path is not None

        output_path.parent.mkdir(parents=True, exist_ok=True)

        af_expr = self._lightweight_denoise_filter()
        command = [
            str(ffmpeg_path),
            "-y",
            "-i",
            str(input_path),
            "-af",
            af_expr,
            "-ar",
            "8000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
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
            raise RuntimeError(f"轻量降噪失败：{detail}") from exc

    def _lightweight_denoise_filter(self) -> str:
        model_path = self.config.rnnoise_model_path
        if model_path and model_path.exists() and self._ffmpeg_has_arnndn():
            model_expr = str(model_path).replace("\\", "/").replace(":", "\\:")
            return f"arnndn=m={model_expr}"
        if self._ffmpeg_has_afftdn():
            return "afftdn=nr=18:nf=-30:tn=1"
        if self._ffmpeg_has_anlmdn():
            return "anlmdn=s=0.08:p=0.002:r=0.01:m=15"
        raise RuntimeError("当前 ffmpeg 不支持可用的轻量降噪滤镜")

    def _load_deepfilter_runtime(self) -> dict:
        if self._df_runtime is not None:
            return self._df_runtime

        self._ensure_deepfilter_logging_streams()
        self._prepare_windows_dll_search_paths()
        self._ensure_torchaudio_compat_for_df()

        try:
            df_enhance_module = importlib.import_module("df.enhance")
            from df.enhance import enhance, init_df, load_audio, save_audio
        except Exception as exc:
            raise RuntimeError(
                "DeepFilterNet 不可用，请先安装 deepfilternet，"
                "并确保 torchaudio 与 DeepFilterNet 兼容。"
            ) from exc

        cache_dir = self._deepfilter_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Redirect DeepFilterNet cache to project-local directory so packaging is controllable.
        setattr(df_enhance_module, "get_cache_dir", lambda: str(cache_dir))

        model_dir = self.config.deepfilter_model_dir or self._find_local_deepfilter_model()
        if model_dir is not None:
            self.config.deepfilter_model_dir = model_dir
        model_base_dir = str(model_dir) if model_dir else None

        try:
            model, df_state, loaded_model_dir = init_df(
                model_base_dir=model_base_dir,
                log_file=None,
            )
            if self.config.deepfilter_model_dir is None:
                loaded_path = Path(loaded_model_dir)
                if loaded_path.exists():
                    self.config.deepfilter_model_dir = loaded_path
        except Exception as exc:
            if model_base_dir is None:
                hint = (
                    "（首次使用需下载模型；离线环境请先将 DeepFilterNet 模型放入 "
                    "models/deepfilternet/DeepFilterNet3）"
                )
            else:
                hint = f"（当前模型目录：{model_base_dir}）"
            raise RuntimeError(f"DeepFilterNet 初始化失败：{exc}{hint}") from exc

        self._df_runtime = {
            "enhance": enhance,
            "load_audio": load_audio,
            "save_audio": save_audio,
            "model": model,
            "df_state": df_state,
        }
        return self._df_runtime

    def _ensure_deepfilter_logging_streams(self) -> None:
        # In windowed PyInstaller builds on Windows, sys.stdout/sys.stderr can be None.
        # DeepFilterNet uses loguru and unconditionally binds console sinks during init,
        # so provide stable devnull-backed streams to keep initialization headless-safe.
        if sys.stdout is None:
            if self._fallback_stdout is None or self._fallback_stdout.closed:
                self._fallback_stdout = open(os.devnull, "w", encoding="utf-8")
            sys.stdout = self._fallback_stdout
        if sys.stderr is None:
            if self._fallback_stderr is None or self._fallback_stderr.closed:
                self._fallback_stderr = open(os.devnull, "w", encoding="utf-8")
            sys.stderr = self._fallback_stderr

    def _enhance_with_deepfilternet(self, input_path: Path, output_path: Path) -> None:
        runtime = self._load_deepfilter_runtime()
        enhance = runtime["enhance"]
        load_audio = runtime["load_audio"]
        save_audio = runtime["save_audio"]
        model = runtime["model"]
        df_state = runtime["df_state"]

        temp_enhanced_path = output_path.with_name(f"{output_path.stem}_df_tmp.wav")
        output_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            audio, _ = load_audio(str(input_path), sr=df_state.sr())
            with torch.no_grad():
                enhanced = enhance(model, df_state, audio)
            save_audio(str(temp_enhanced_path), enhanced, df_state.sr())
            self.audio_service.convert_to_standard(temp_enhanced_path, output_path)
        except Exception as exc:
            raise RuntimeError(f"DeepFilterNet 增强失败：{exc}") from exc
        finally:
            self._safe_unlink(temp_enhanced_path)

    def _deepfilter_cache_dir(self) -> Path:
        return self.config.temp_dir / "deepfilternet_cache"

    def _find_local_deepfilter_model(self) -> Optional[Path]:
        candidates = [
            self.config.project_root / "models" / "deepfilternet" / "DeepFilterNet3",
            self.config.project_root / "models" / "deepfilternet" / "DeepFilterNet2",
            self.config.project_root / "models" / "deepfilternet" / "DeepFilterNet",
            self.config.project_root / "models" / "DeepFilterNet3",
            self.config.project_root / "models" / "DeepFilterNet2",
            self.config.project_root / "models" / "DeepFilterNet",
        ]
        for candidate in candidates:
            if not candidate.exists() or not candidate.is_dir():
                continue
            if (candidate / "config.ini").exists() and (candidate / "checkpoints").is_dir():
                return candidate
        return None

    @staticmethod
    def _bits_from_subtype(subtype: str) -> int:
        normalized = (subtype or "").upper()
        if "PCM_16" in normalized:
            return 16
        if "PCM_24" in normalized:
            return 24
        if "PCM_32" in normalized:
            return 32
        if "FLOAT" in normalized:
            return 32
        if "DOUBLE" in normalized:
            return 64
        return 0

    def _ensure_torchaudio_compat_for_df(self) -> None:
        self._prepare_windows_dll_search_paths()
        try:
            import torchaudio as ta
        except Exception as exc:
            raise RuntimeError(f"DeepFilterNet 依赖 torchaudio，当前加载失败：{exc}") from exc

        common_mod = sys.modules.get("torchaudio.backend.common")
        if common_mod is None:
            backend_mod = sys.modules.get("torchaudio.backend")
            if backend_mod is None:
                backend_mod = types.ModuleType("torchaudio.backend")
                sys.modules["torchaudio.backend"] = backend_mod

            @dataclass
            class AudioMetaData:
                sample_rate: int
                num_frames: int
                num_channels: int
                bits_per_sample: int
                encoding: str

            common_mod = types.ModuleType("torchaudio.backend.common")
            common_mod.AudioMetaData = AudioMetaData
            sys.modules["torchaudio.backend.common"] = common_mod
            setattr(backend_mod, "common", common_mod)

        AudioMetaData = getattr(common_mod, "AudioMetaData")

        def _info(file: str, **kwargs: Any):
            file_info = sf.info(file)
            return AudioMetaData(
                sample_rate=int(file_info.samplerate),
                num_frames=int(file_info.frames),
                num_channels=int(file_info.channels),
                bits_per_sample=self._bits_from_subtype(file_info.subtype),
                encoding=str(file_info.subtype or ""),
            )

        def _load(
            file: str,
            frame_offset: int = 0,
            num_frames: int = -1,
            channels_first: bool = True,
            **kwargs: Any,
        ):
            start = max(0, int(frame_offset or 0))
            frames = int(num_frames) if num_frames is not None else -1
            if frames < 0:
                samples, sample_rate = sf.read(
                    file,
                    dtype="float32",
                    always_2d=True,
                    start=start,
                )
            else:
                samples, sample_rate = sf.read(
                    file,
                    dtype="float32",
                    always_2d=True,
                    start=start,
                    frames=frames,
                )
            tensor = torch.from_numpy(samples.T.copy())
            if not channels_first:
                tensor = tensor.T
            return tensor, int(sample_rate)

        def _save(
            file: str,
            src: torch.Tensor | np.ndarray,
            sample_rate: int,
            channels_first: bool = True,
            **kwargs: Any,
        ):
            if isinstance(src, torch.Tensor):
                samples = src.detach().cpu().numpy()
            else:
                samples = np.asarray(src)
            if samples.ndim == 1:
                samples = samples[np.newaxis, :]
            if channels_first:
                samples = samples.T
            subtype = "PCM_16" if samples.dtype == np.int16 else None
            sf.write(file, samples, int(sample_rate), subtype=subtype)

        # Force a stable compatibility path for DeepFilterNet on torchaudio 2.10+.
        setattr(ta, "info", _info)
        setattr(ta, "load", _load)
        setattr(ta, "save", _save)

    def _prepare_windows_dll_search_paths(self) -> None:
        if self._dll_search_path_prepared or not sys.platform.startswith("win"):
            return

        candidate_dirs = [
            self.config.project_root,
            self.config.project_root / "DeepFilterLib.libs",
            self.config.project_root / "libdf",
            self.config.project_root / "torch" / "lib",
            self.config.project_root / "torchaudio" / "lib",
            self.config.project_root / "shiboken6",
            self.config.project_root / "PySide6",
            self.config.project_root / "tools" / "ffmpeg",
        ]

        valid_dirs: list[str] = []
        seen: set[str] = set()
        for candidate in candidate_dirs:
            if not candidate.exists() or not candidate.is_dir():
                continue
            resolved = str(candidate.resolve())
            lowered = resolved.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            valid_dirs.append(resolved)

        if valid_dirs:
            path_prefix = os.pathsep.join(valid_dirs)
            current_path = os.environ.get("PATH", "")
            os.environ["PATH"] = path_prefix + (os.pathsep + current_path if current_path else "")

            add_dll_directory = getattr(os, "add_dll_directory", None)
            if add_dll_directory is not None:
                for directory in valid_dirs:
                    try:
                        handle = add_dll_directory(directory)
                    except OSError:
                        continue
                    self._dll_directory_handles.append(handle)

        self._dll_search_path_prepared = True

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        for _ in range(3):
            try:
                path.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.05)
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            pass
