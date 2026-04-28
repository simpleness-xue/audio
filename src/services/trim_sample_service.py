from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Optional

import numpy as np

from src.domain.models import AppConfig, TrimSampleProfile, TrimSampleRecord


FEATURE_VERSION = "v1"
FEATURE_NAMES = (
    "rms_db",
    "peak_db",
    "snr_db",
    "zero_crossing_rate",
    "spectral_centroid",
    "spectral_bandwidth",
    "spectral_flatness",
    "low_band_ratio",
    "mid_band_ratio",
    "high_band_ratio",
)
SAMPLE_AUDIO_FORMAT = "8000Hz / mono / WAV / PCM_16"
MIN_POSITIVE_DURATION_MS = 300
MIN_NEGATIVE_DURATION_MS = 150


def extract_trim_sample_features(
    samples: np.ndarray,
    sample_rate: int,
    *,
    resample_func: Optional[Any] = None,
) -> np.ndarray:
    mono = _to_mono(samples)
    if sample_rate <= 0 or mono.size == 0:
        return np.zeros(len(FEATURE_NAMES), dtype=np.float32)
    if sample_rate != 8000:
        if resample_func is not None:
            mono = resample_func(mono, sample_rate, 8000)
        else:
            mono = _linear_resample(mono, sample_rate, 8000)
        sample_rate = 8000

    values = np.nan_to_num(mono.astype(np.float32, copy=False), copy=False)
    values = np.clip(values, -1.0, 1.0)
    abs_values = np.abs(values)
    rms = math.sqrt(float(np.mean(values * values)) + 1e-12)
    peak = float(np.max(abs_values)) if abs_values.size else 0.0
    rms_db = 20.0 * math.log10(max(rms, 1e-8))
    peak_db = 20.0 * math.log10(max(peak, 1e-8))

    frame_db = _frame_rms_db(values, sample_rate)
    noise_floor = float(np.percentile(frame_db, 20)) if frame_db.size else -80.0
    snr_db = float(rms_db - noise_floor)

    if values.size > 1:
        signs = np.signbit(values).astype(np.int8)
        zero_crossing_rate = float(np.mean(np.abs(np.diff(signs))))
    else:
        zero_crossing_rate = 0.0

    spectrum_source = values
    if spectrum_source.size < 256:
        spectrum_source = np.pad(spectrum_source, (0, 256 - spectrum_source.size))
    window = np.hanning(spectrum_source.size).astype(np.float32)
    spectrum = np.fft.rfft(spectrum_source * window)
    power = (np.abs(spectrum).astype(np.float64) ** 2) + 1e-12
    freqs = np.fft.rfftfreq(spectrum_source.size, d=1.0 / sample_rate)
    total_power = float(np.sum(power))
    if total_power <= 0.0:
        spectral_centroid = 0.0
        spectral_bandwidth = 0.0
        spectral_flatness = 0.0
        low_band_ratio = 0.0
        mid_band_ratio = 0.0
        high_band_ratio = 0.0
    else:
        spectral_centroid = float(np.sum(freqs * power) / total_power)
        spectral_bandwidth = float(np.sqrt(np.sum(((freqs - spectral_centroid) ** 2) * power) / total_power))
        spectral_flatness = float(np.exp(np.mean(np.log(power))) / (np.mean(power) + 1e-12))
        low_band_ratio = _band_ratio(freqs, power, 0.0, 300.0)
        mid_band_ratio = _band_ratio(freqs, power, 300.0, 3400.0)
        high_band_ratio = _band_ratio(freqs, power, 3400.0, 4000.0)

    return np.asarray(
        [
            rms_db,
            peak_db,
            snr_db,
            zero_crossing_rate,
            spectral_centroid,
            spectral_bandwidth,
            spectral_flatness,
            low_band_ratio,
            mid_band_ratio,
            high_band_ratio,
        ],
        dtype=np.float32,
    )


def score_trim_sample_audio(samples: np.ndarray, sample_rate: int, profile: TrimSampleProfile) -> dict[str, float]:
    if not profile.enabled:
        return {"positive_similarity": 0.0, "negative_similarity": 0.0, "sample_score": 0.0}
    feature = extract_trim_sample_features(samples, sample_rate)
    mean = np.asarray(profile.feature_mean, dtype=np.float32)
    std = np.asarray(profile.feature_std, dtype=np.float32)
    positive_center = np.asarray(profile.positive_center, dtype=np.float32)
    negative_center = np.asarray(profile.negative_center, dtype=np.float32)
    if mean.size != feature.size or std.size != feature.size:
        return {"positive_similarity": 0.0, "negative_similarity": 0.0, "sample_score": 0.0}
    safe_std = np.where(np.abs(std) < 1e-6, 1.0, std)
    vector = (feature - mean) / safe_std
    positive_similarity = _sample_profile_similarity(
        vector,
        positive_center,
        _profile_vectors(profile.positive_vectors, feature.size),
    )
    negative_similarity = _sample_profile_similarity(
        vector,
        negative_center,
        _profile_vectors(profile.negative_vectors, feature.size),
    )
    return {
        "positive_similarity": float(positive_similarity),
        "negative_similarity": float(negative_similarity),
        "sample_score": float(positive_similarity - negative_similarity),
    }


class TrimSampleService:
    def __init__(self, config: AppConfig, audio_service: Any, logger: Any = None) -> None:
        self.config = config
        self.audio_service = audio_service
        self.logger = logger
        self.sample_dir = Path(config.trim_sample_dir)
        self.manifest_path = self.sample_dir / "manifest.jsonl"
        self.positive_dir = self.sample_dir / "positive"
        self.negative_dir = self.sample_dir / "negative"
        self.cache_dir = self.sample_dir / "cache"
        self.features_path = self.cache_dir / "features_v1.npz"
        self.profile_path = self.cache_dir / "profile_v1.json"

    def ensure_directories(self) -> None:
        for directory in (self.sample_dir, self.positive_dir, self.negative_dir, self.cache_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def save_trim_label(
        self,
        source_path: Path,
        start_ms: int,
        end_ms: int,
        *,
        label_source: str = "manual_confirmed",
        trim_model_precision: str = "high",
        note: str = "",
    ) -> dict[str, Any]:
        self.ensure_directories()
        source_path = Path(source_path)
        duration_ms = self._source_duration_ms(source_path)
        start_ms = max(0, min(int(start_ms), duration_ms))
        end_ms = max(0, min(int(end_ms), duration_ms))
        if end_ms <= start_ms:
            raise RuntimeError("裁剪样本范围无效，请先选择有效的保留片段。")

        source_hash = self._hash_file(source_path)
        existing_keys = self._manifest_keys()
        positive_saved = self._save_segment_record(
            source_path,
            source_hash,
            "positive",
            start_ms,
            end_ms,
            label_source=label_source,
            trim_model_precision=trim_model_precision,
            note=note,
            existing_keys=existing_keys,
        )
        negative_saved = 0
        negative_saved += self._save_segment_record(
            source_path,
            source_hash,
            "negative",
            0,
            start_ms,
            label_source=label_source,
            trim_model_precision=trim_model_precision,
            note=note,
            negative_type="trimmed_before",
            existing_keys=existing_keys,
        )
        negative_saved += self._save_segment_record(
            source_path,
            source_hash,
            "negative",
            end_ms,
            duration_ms,
            label_source=label_source,
            trim_model_precision=trim_model_precision,
            note=note,
            negative_type="trimmed_after",
            existing_keys=existing_keys,
        )
        return self._result_payload(positive_saved, negative_saved)

    def save_no_speech_label(
        self,
        source_path: Path,
        *,
        label_source: str = "manual_confirmed",
        trim_model_precision: str = "high",
        note: str = "",
    ) -> dict[str, Any]:
        self.ensure_directories()
        source_path = Path(source_path)
        duration_ms = self._source_duration_ms(source_path)
        source_hash = self._hash_file(source_path)
        existing_keys = self._manifest_keys()
        negative_saved = self._save_segment_record(
            source_path,
            source_hash,
            "negative",
            0,
            duration_ms,
            label_source=label_source,
            trim_model_precision=trim_model_precision,
            note=note,
            negative_type="no_speech_file",
            existing_keys=existing_keys,
        )
        return self._result_payload(0, negative_saved)

    def status(self, *, precision: str = "high", build_profile: bool = False) -> dict[str, Any]:
        if str(precision or "").strip().lower() != "high":
            return self._status_payload(
                enabled=False,
                positive_count=0,
                negative_count=0,
                profile_ready=False,
                cache_status="skipped",
                message="样本集仅对高精度人声模型生效。",
            )

        if build_profile:
            profile = self.load_profile_for_precision("high", force_reload=True)
            return self._status_from_profile(profile)

        records = self._valid_records()
        positive_count = sum(1 for record in records if record.get("label") == "positive")
        negative_count = sum(1 for record in records if record.get("label") == "negative")
        enough = (
            positive_count >= int(self.config.trim_sample_min_positive)
            and negative_count >= int(self.config.trim_sample_min_negative)
        )
        cache_status = "valid" if self.features_path.exists() and self.profile_path.exists() else "missing"
        enabled = bool(self.config.trim_sample_guided_enabled and enough)
        if not self.config.trim_sample_guided_enabled:
            message = "样本辅助未启用，当前只收集样本。"
        elif enough:
            message = "样本辅助已启用，仅对高精度人声模型生效。"
        else:
            message = "样本数量不足，暂未启用样本辅助。"
        return self._status_payload(
            enabled=enabled,
            positive_count=positive_count,
            negative_count=negative_count,
            profile_ready=enabled and cache_status == "valid",
            cache_status=cache_status,
            message=message,
        )

    def reload(self) -> dict[str, Any]:
        profile = self.load_profile_for_precision("high", force_reload=True)
        return self._status_from_profile(profile)

    def list_samples(self) -> dict[str, Any]:
        self.ensure_directories()
        samples: list[dict[str, Any]] = []
        for record in self._read_manifest_records():
            sample_id = str(record.get("sample_id", "")).strip()
            if not sample_id:
                continue
            saved = bool(record.get("saved", True))
            segment_file = str(record.get("segment_file", "")).strip()
            segment_path = self._safe_sample_file_path(segment_file) if segment_file else None
            exists = bool(segment_path and segment_path.exists())
            if not saved and not exists:
                continue
            samples.append(self._sample_payload(record, segment_path, exists))
        samples.sort(key=lambda item: (str(item.get("created_at", "")), str(item.get("sample_id", ""))), reverse=True)
        status = self.status(precision="high", build_profile=False)
        return {
            "samples": samples,
            "total_count": len(samples),
            "status": status,
        }

    def remove_samples(self, sample_ids: list[str]) -> dict[str, Any]:
        self.ensure_directories()
        requested_ids = {str(sample_id).strip() for sample_id in sample_ids if str(sample_id).strip()}
        if not requested_ids:
            status = self.status(precision="high", build_profile=False)
            return {
                "requested_count": 0,
                "removed_count": 0,
                "deleted_file_count": 0,
                "missing_file_count": 0,
                "unsafe_file_count": 0,
                **status,
            }

        records = self._read_manifest_records()
        kept_records: list[dict[str, Any]] = []
        removed_records: list[dict[str, Any]] = []
        for record in records:
            sample_id = str(record.get("sample_id", "")).strip()
            if sample_id in requested_ids:
                removed_records.append(record)
            else:
                kept_records.append(record)

        deleted_file_count = 0
        missing_file_count = 0
        unsafe_file_count = 0
        for record in removed_records:
            segment_file = str(record.get("segment_file", "")).strip()
            if not segment_file:
                continue
            sample_path = self._safe_sample_file_path(segment_file)
            if sample_path is None:
                unsafe_file_count += 1
                continue
            if not sample_path.exists():
                missing_file_count += 1
                continue
            if not sample_path.is_file():
                unsafe_file_count += 1
                continue
            sample_path.unlink()
            deleted_file_count += 1

        if removed_records:
            self._write_manifest_records(kept_records)
            self._invalidate_cache()

        status = self.status(precision="high", build_profile=False)
        return {
            "requested_count": len(requested_ids),
            "removed_count": len(removed_records),
            "deleted_file_count": deleted_file_count,
            "missing_file_count": missing_file_count,
            "unsafe_file_count": unsafe_file_count,
            **status,
        }

    def load_profile_for_precision(
        self,
        precision: str,
        *,
        force_reload: bool = False,
    ) -> TrimSampleProfile:
        if str(precision or "").strip().lower() != "high":
            return TrimSampleProfile(
                enabled=False,
                message="样本集仅对高精度人声模型生效。",
                cache_status="skipped",
            )
        if not self.config.trim_sample_guided_enabled:
            return TrimSampleProfile(
                enabled=False,
                message="样本辅助未启用，当前只收集样本。",
                cache_status="disabled",
                sample_weight=float(self.config.trim_sample_weight),
                negative_veto=bool(self.config.trim_sample_negative_veto),
                negative_veto_margin=float(self.config.trim_sample_negative_veto_margin),
            )
        return self._build_or_load_profile(force_reload=force_reload)

    def _build_or_load_profile(self, *, force_reload: bool = False) -> TrimSampleProfile:
        self.ensure_directories()
        manifest_hash = self._manifest_hash()
        records = self._valid_records()
        positive_count = sum(1 for record in records if record.get("label") == "positive")
        negative_count = sum(1 for record in records if record.get("label") == "negative")
        if positive_count < int(self.config.trim_sample_min_positive) or negative_count < int(self.config.trim_sample_min_negative):
            return TrimSampleProfile(
                enabled=False,
                positive_count=positive_count,
                negative_count=negative_count,
                feature_version=FEATURE_VERSION,
                message="样本数量不足，暂未启用样本辅助。",
                cache_status="insufficient",
                manifest_hash=manifest_hash,
                sample_weight=float(self.config.trim_sample_weight),
                negative_veto=bool(self.config.trim_sample_negative_veto),
                negative_veto_margin=float(self.config.trim_sample_negative_veto_margin),
            )

        if not force_reload:
            cached = self._load_cached_profile(manifest_hash)
            if cached is not None:
                return cached
        return self._rebuild_cache(records, manifest_hash)

    def _load_cached_profile(self, manifest_hash: str) -> Optional[TrimSampleProfile]:
        if not self.features_path.exists() or not self.profile_path.exists():
            return None
        try:
            meta = json.loads(self.profile_path.read_text(encoding="utf-8"))
            if meta.get("feature_version") != FEATURE_VERSION or meta.get("manifest_hash") != manifest_hash:
                return None
            data = np.load(self.features_path, allow_pickle=False)
            if "positive_vectors" not in data.files or "negative_vectors" not in data.files:
                return None
            profile = TrimSampleProfile(
                enabled=bool(
                    self.config.trim_sample_guided_enabled
                    and int(meta.get("positive_count", 0)) >= int(self.config.trim_sample_min_positive)
                    and int(meta.get("negative_count", 0)) >= int(self.config.trim_sample_min_negative)
                ),
                positive_count=int(meta.get("positive_count", 0)),
                negative_count=int(meta.get("negative_count", 0)),
                feature_version=FEATURE_VERSION,
                positive_center=data["positive_center"].astype(np.float32),
                negative_center=data["negative_center"].astype(np.float32),
                positive_vectors=data["positive_vectors"].astype(np.float32),
                negative_vectors=data["negative_vectors"].astype(np.float32),
                feature_mean=data["feature_mean"].astype(np.float32),
                feature_std=data["feature_std"].astype(np.float32),
                updated_at=str(meta.get("updated_at", "")),
                message="样本辅助已启用，仅对高精度人声模型生效。",
                cache_status="valid",
                manifest_hash=manifest_hash,
                nonstandard_count=int(meta.get("nonstandard_count", 0)),
                sample_weight=float(self.config.trim_sample_weight),
                negative_veto=bool(self.config.trim_sample_negative_veto),
                negative_veto_margin=float(self.config.trim_sample_negative_veto_margin),
            )
            return profile
        except Exception as exc:
            self._log(f"裁剪样本缓存读取失败，将重建：{exc}")
            return None

    def _rebuild_cache(self, records: list[dict[str, Any]], manifest_hash: str) -> TrimSampleProfile:
        positive_features: list[np.ndarray] = []
        negative_features: list[np.ndarray] = []
        nonstandard_count = 0
        for record in records:
            segment_path = self._safe_sample_file_path(str(record.get("segment_file", "")))
            if segment_path is None or not segment_path.exists():
                continue
            try:
                samples, sample_rate = self.audio_service.load_audio(segment_path)
                if sample_rate != 8000:
                    nonstandard_count += 1
                feature = extract_trim_sample_features(
                    samples,
                    sample_rate,
                    resample_func=self.audio_service.resample,
                )
            except Exception as exc:
                self._log(f"裁剪样本特征提取失败，已跳过 {segment_path.name}：{exc}")
                continue
            if record.get("label") == "positive":
                positive_features.append(feature)
            elif record.get("label") == "negative":
                negative_features.append(feature)

        positive_count = len(positive_features)
        negative_count = len(negative_features)
        if positive_count < int(self.config.trim_sample_min_positive) or negative_count < int(self.config.trim_sample_min_negative):
            return TrimSampleProfile(
                enabled=False,
                positive_count=positive_count,
                negative_count=negative_count,
                feature_version=FEATURE_VERSION,
                message="可用样本数量不足，暂未启用样本辅助。",
                cache_status="insufficient",
                manifest_hash=manifest_hash,
                nonstandard_count=nonstandard_count,
                sample_weight=float(self.config.trim_sample_weight),
                negative_veto=bool(self.config.trim_sample_negative_veto),
                negative_veto_margin=float(self.config.trim_sample_negative_veto_margin),
            )

        positive_array = np.vstack(positive_features).astype(np.float32)
        negative_array = np.vstack(negative_features).astype(np.float32)
        all_features = np.vstack([positive_array, negative_array]).astype(np.float32)
        feature_mean = all_features.mean(axis=0).astype(np.float32)
        feature_std = all_features.std(axis=0).astype(np.float32)
        feature_std = np.where(np.abs(feature_std) < 1e-6, 1.0, feature_std).astype(np.float32)
        positive_norm = (positive_array - feature_mean) / feature_std
        negative_norm = (negative_array - feature_mean) / feature_std
        positive_center = positive_norm.mean(axis=0).astype(np.float32)
        negative_center = negative_norm.mean(axis=0).astype(np.float32)
        updated_at = datetime.now().astimezone().isoformat(timespec="seconds")

        np.savez(
            self.features_path,
            positive_features=positive_array,
            negative_features=negative_array,
            positive_center=positive_center,
            negative_center=negative_center,
            positive_vectors=positive_norm,
            negative_vectors=negative_norm,
            feature_mean=feature_mean,
            feature_std=feature_std,
        )
        self.profile_path.write_text(
            json.dumps(
                {
                    "feature_version": FEATURE_VERSION,
                    "feature_names": list(FEATURE_NAMES),
                    "manifest_hash": manifest_hash,
                    "positive_count": positive_count,
                    "negative_count": negative_count,
                    "updated_at": updated_at,
                    "nonstandard_count": nonstandard_count,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return TrimSampleProfile(
            enabled=bool(self.config.trim_sample_guided_enabled),
            positive_count=positive_count,
            negative_count=negative_count,
            feature_version=FEATURE_VERSION,
            positive_center=positive_center,
            negative_center=negative_center,
            positive_vectors=positive_norm,
            negative_vectors=negative_norm,
            feature_mean=feature_mean,
            feature_std=feature_std,
            updated_at=updated_at,
            message="样本辅助已启用，仅对高精度人声模型生效。",
            cache_status="rebuilt",
            manifest_hash=manifest_hash,
            nonstandard_count=nonstandard_count,
            sample_weight=float(self.config.trim_sample_weight),
            negative_veto=bool(self.config.trim_sample_negative_veto),
            negative_veto_margin=float(self.config.trim_sample_negative_veto_margin),
        )

    def _save_segment_record(
        self,
        source_path: Path,
        source_hash: str,
        label: str,
        start_ms: int,
        end_ms: int,
        *,
        label_source: str,
        trim_model_precision: str,
        note: str,
        existing_keys: set[str],
        negative_type: str = "",
    ) -> int:
        duration_ms = max(0, int(end_ms) - int(start_ms))
        if duration_ms <= 0:
            return 0
        dedupe_key = self._dedupe_key(source_hash, start_ms, end_ms, label)
        if dedupe_key in existing_keys:
            return 0

        min_duration = MIN_POSITIVE_DURATION_MS if label == "positive" else MIN_NEGATIVE_DURATION_MS
        should_save = duration_ms >= min_duration
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
        suffix = "pos" if label == "positive" else (negative_type or "neg")
        sample_id = f"{datetime.now():%Y%m%d_%H%M%S}_{source_hash[:8]}_{start_ms}_{end_ms}_{suffix}"
        relative_segment = ""
        skip_reason = "" if should_save else "duration_too_short"
        if should_save:
            target_dir = self.positive_dir if label == "positive" else self.negative_dir
            relative_segment = f"{label}/{sample_id}.wav"
            target_path = target_dir / f"{sample_id}.wav"
            self.audio_service.write_standard_segment(source_path, target_path, start_ms, end_ms)

        record = TrimSampleRecord(
            sample_id=sample_id,
            source_file=str(source_path),
            source_hash=source_hash,
            segment_file=relative_segment,
            label=label,
            negative_type=negative_type,
            start_ms=int(start_ms),
            end_ms=int(end_ms),
            duration_ms=duration_ms,
            label_source=label_source,
            trim_model_precision=trim_model_precision,
            created_at=created_at,
            note=note,
            saved=should_save,
            skip_reason=skip_reason,
        )
        self._append_record(record)
        existing_keys.add(dedupe_key)
        return 1 if should_save else 0

    def _result_payload(self, positive_saved: int, negative_saved: int) -> dict[str, Any]:
        status = self.status(precision="high", build_profile=False)
        payload = {
            "positive_saved": int(positive_saved),
            "negative_saved": int(negative_saved),
            "sample_audio_format": SAMPLE_AUDIO_FORMAT,
            "sample_guided_enabled": bool(status.get("enabled")),
        }
        payload.update(status)
        return payload

    def _status_from_profile(self, profile: TrimSampleProfile) -> dict[str, Any]:
        return self._status_payload(
            enabled=profile.enabled,
            positive_count=profile.positive_count,
            negative_count=profile.negative_count,
            profile_ready=profile.enabled,
            cache_status=profile.cache_status,
            message=profile.message,
            nonstandard_count=profile.nonstandard_count,
        )

    def _status_payload(
        self,
        *,
        enabled: bool,
        positive_count: int,
        negative_count: int,
        profile_ready: bool,
        cache_status: str,
        message: str,
        nonstandard_count: int = 0,
    ) -> dict[str, Any]:
        return {
            "enabled": bool(enabled),
            "active_for_precision": "high",
            "positive_count": int(positive_count),
            "negative_count": int(negative_count),
            "profile_ready": bool(profile_ready),
            "cache_status": cache_status,
            "message": message,
            "sample_dir": str(self.sample_dir),
            "sample_audio_format": SAMPLE_AUDIO_FORMAT,
            "guided_config_enabled": bool(self.config.trim_sample_guided_enabled),
            "min_positive": int(self.config.trim_sample_min_positive),
            "min_negative": int(self.config.trim_sample_min_negative),
            "nonstandard_count": int(nonstandard_count),
        }

    def _sample_payload(self, record: dict[str, Any], segment_path: Optional[Path], exists: bool) -> dict[str, Any]:
        source_file = str(record.get("source_file", ""))
        source_name = Path(source_file).name or source_file.replace("\\", "/").rsplit("/", 1)[-1]
        label = str(record.get("label", "")).strip().lower()
        negative_type = str(record.get("negative_type", "")).strip()
        return {
            "sample_id": str(record.get("sample_id", "")),
            "label": label,
            "label_text": self._sample_label_text(label, negative_type),
            "negative_type": negative_type,
            "source_file": source_file,
            "source_name": source_name,
            "segment_file": str(record.get("segment_file", "")),
            "segment_path": str(segment_path) if segment_path else "",
            "exists": bool(exists),
            "saved": bool(record.get("saved", True)),
            "start_ms": int(record.get("start_ms", 0) or 0),
            "end_ms": int(record.get("end_ms", 0) or 0),
            "duration_ms": int(record.get("duration_ms", 0) or 0),
            "label_source": str(record.get("label_source", "")),
            "trim_model_precision": str(record.get("trim_model_precision", "")),
            "created_at": str(record.get("created_at", "")),
            "note": str(record.get("note", "")),
        }

    @staticmethod
    def _sample_label_text(label: str, negative_type: str) -> str:
        if label == "positive":
            return "正样本"
        if negative_type == "trimmed_before":
            return "负样本：裁剪前"
        if negative_type == "trimmed_after":
            return "负样本：裁剪后"
        if negative_type == "no_speech_file":
            return "负样本：无有效人声"
        if negative_type == "silence":
            return "负样本：空白片段"
        if negative_type == "transient_pop":
            return "负样本：音爆/脉冲"
        if negative_type == "downloaded_noise":
            return "负样本：公开噪声"
        if label == "negative":
            return "负样本"
        return "未知样本"

    def _append_record(self, record: TrimSampleRecord) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with self.manifest_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(asdict(record), ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")

    def _write_manifest_records(self, records: list[dict[str, Any]]) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.manifest_path.with_name(f"{self.manifest_path.name}.tmp")
        with temp_path.open("w", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
                stream.write("\n")
        temp_path.replace(self.manifest_path)

    def _safe_sample_file_path(self, segment_file: str) -> Optional[Path]:
        clean_segment = str(segment_file or "").strip().replace("\\", "/")
        if not clean_segment:
            return None
        root = self.sample_dir.resolve()
        target = (self.sample_dir / clean_segment).resolve()
        if target == root or root not in target.parents:
            return None
        return target

    def _invalidate_cache(self) -> None:
        for cache_path in (self.features_path, self.profile_path):
            try:
                if cache_path.exists() and cache_path.is_file():
                    cache_path.unlink()
            except Exception as exc:
                self._log(f"裁剪样本缓存清理失败：{cache_path.name}，{exc}")

    def _manifest_keys(self) -> set[str]:
        keys: set[str] = set()
        for record in self._read_manifest_records():
            try:
                keys.add(
                    self._dedupe_key(
                        str(record.get("source_hash", "")),
                        int(record.get("start_ms", 0)),
                        int(record.get("end_ms", 0)),
                        str(record.get("label", "")),
                    )
                )
            except Exception:
                continue
        return keys

    def _valid_records(self) -> list[dict[str, Any]]:
        allow_auto = bool(self.config.trim_sample_allow_accepted_auto)
        valid: list[dict[str, Any]] = []
        for record in self._read_manifest_records():
            label = str(record.get("label", "")).strip().lower()
            if label not in {"positive", "negative"}:
                continue
            label_source = str(record.get("label_source", "manual_confirmed")).strip()
            if label_source == "accepted_auto" and not allow_auto:
                continue
            if not bool(record.get("saved", True)):
                continue
            segment_file = str(record.get("segment_file", "")).strip()
            if not segment_file:
                continue
            segment_path = self._safe_sample_file_path(segment_file)
            if segment_path is None or not segment_path.exists():
                continue
            valid.append(record)
        return valid

    def _read_manifest_records(self) -> list[dict[str, Any]]:
        if not self.manifest_path.exists():
            return []
        records: list[dict[str, Any]] = []
        try:
            lines = self.manifest_path.read_text(encoding="utf-8").splitlines()
        except Exception as exc:
            self._log(f"裁剪样本 manifest 读取失败：{exc}")
            return []
        for line in lines:
            text = line.strip()
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                records.append(data)
        return records

    def _source_duration_ms(self, source_path: Path) -> int:
        metadata = self.audio_service.inspect(source_path)
        return max(0, int(round(float(metadata.duration_seconds) * 1000)))

    def _manifest_hash(self) -> str:
        digest = hashlib.sha256()
        digest.update(FEATURE_VERSION.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(bool(self.config.trim_sample_allow_accepted_auto)).encode("ascii"))
        if self.manifest_path.exists():
            digest.update(self.manifest_path.read_bytes())
        return digest.hexdigest()

    @staticmethod
    def _hash_file(file_path: Path) -> str:
        digest = hashlib.sha256()
        with file_path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _dedupe_key(source_hash: str, start_ms: int, end_ms: int, label: str) -> str:
        return f"{source_hash}:{int(start_ms)}:{int(end_ms)}:{label}"

    def _log(self, message: str) -> None:
        if self.logger is not None:
            self.logger.warning(message)


def _frame_rms_db(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    frame_size = max(1, int(sample_rate * 0.025))
    hop_size = max(1, int(sample_rate * 0.01))
    if samples.size < frame_size:
        samples = np.pad(samples, (0, frame_size - samples.size))
    values: list[float] = []
    for start in range(0, max(1, samples.size - frame_size + 1), hop_size):
        frame = samples[start : start + frame_size]
        if frame.size == 0:
            continue
        rms = math.sqrt(float(np.mean(frame * frame)) + 1e-12)
        values.append(20.0 * math.log10(max(rms, 1e-8)))
    return np.asarray(values or [-80.0], dtype=np.float32)


def _band_ratio(freqs: np.ndarray, power: np.ndarray, low_hz: float, high_hz: float) -> float:
    total = float(np.sum(power))
    if total <= 0.0:
        return 0.0
    mask = (freqs >= low_hz) & (freqs < high_hz)
    if not np.any(mask):
        return 0.0
    return float(np.sum(power[mask]) / total)


def _cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    left_norm = float(np.linalg.norm(left))
    right_norm = float(np.linalg.norm(right))
    if left_norm <= 1e-8 or right_norm <= 1e-8:
        return 0.0
    return float(np.dot(left, right) / (left_norm * right_norm))


def _profile_vectors(value: Any, feature_size: int) -> Optional[np.ndarray]:
    if value is None:
        return None
    vectors = np.asarray(value, dtype=np.float32)
    if vectors.ndim == 1:
        vectors = vectors.reshape(1, -1)
    if vectors.ndim != 2 or vectors.shape[1] != feature_size or vectors.shape[0] == 0:
        return None
    return vectors


def _sample_profile_similarity(
    vector: np.ndarray,
    center: np.ndarray,
    vectors: Optional[np.ndarray],
) -> float:
    center_similarity = _cosine_similarity(vector, center)
    if vectors is None:
        return center_similarity

    vector_norm = float(np.linalg.norm(vector))
    if vector_norm <= 1e-8:
        return center_similarity
    vector_norms = np.linalg.norm(vectors, axis=1)
    valid = vector_norms > 1e-8
    if not np.any(valid):
        return center_similarity

    similarities = np.dot(vectors[valid], vector) / (vector_norms[valid] * vector_norm)
    similarities = similarities[np.isfinite(similarities)]
    if similarities.size == 0:
        return center_similarity

    top_count = min(5, int(similarities.size))
    top_values = np.partition(similarities, similarities.size - top_count)[-top_count:]
    prototype_similarity = (0.65 * float(np.max(top_values))) + (0.35 * float(np.mean(top_values)))
    return float((0.25 * center_similarity) + (0.75 * prototype_similarity))


def _linear_resample(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if samples.size == 0:
        return np.array([], dtype=np.float32)
    if source_rate == target_rate:
        return samples.astype(np.float32, copy=False)
    duration = len(samples) / float(source_rate)
    target_length = max(1, int(round(duration * target_rate)))
    original_x = np.linspace(0, duration, num=len(samples), endpoint=False)
    target_x = np.linspace(0, duration, num=target_length, endpoint=False)
    return np.interp(target_x, original_x, samples).astype(np.float32)


def _to_mono(samples: np.ndarray) -> np.ndarray:
    values = np.asarray(samples, dtype=np.float32)
    if values.ndim == 1:
        return values
    if values.size == 0:
        return np.array([], dtype=np.float32)
    if values.shape[1] == 1:
        return values[:, 0].astype(np.float32)
    return np.mean(values, axis=1, dtype=np.float32)
