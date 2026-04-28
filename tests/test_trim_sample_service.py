import json
import logging
from pathlib import Path

import numpy as np
import soundfile as sf

from src.domain.models import AppConfig
from src.services.audio_service import AudioService
from src.services.trim_sample_service import TrimSampleService
from src.webapp.state import WebAppState


def _write_sample_source(path: Path, *, sample_rate: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    silence = np.zeros(int(sample_rate * 0.4), dtype=np.float32)
    timeline = np.linspace(0, 0.8, int(sample_rate * 0.8), endpoint=False)
    tone = (0.35 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    samples = np.concatenate([silence, tone, silence])
    sf.write(path, samples, sample_rate)


def _config(tmp_path: Path) -> AppConfig:
    config = AppConfig.build(tmp_path, tmp_path)
    config.trim_model_precision = "high"
    config.trim_detection_mode = "speech"
    return config


def test_save_trim_label_writes_standard_positive_and_negative_samples(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "source.wav"
    _write_sample_source(source, sample_rate=16000)

    result = service.save_trim_label(source, 400, 1200, trim_model_precision="high")

    assert result["positive_saved"] == 1
    assert result["negative_saved"] == 2
    sample_files = sorted((config.trim_sample_dir).glob("*/*.wav"))
    assert len(sample_files) == 3
    for sample_file in sample_files:
        info = sf.info(str(sample_file))
        assert info.samplerate == 8000
        assert info.channels == 1
        assert info.format == "WAV"
        assert info.subtype == "PCM_16"


def test_save_no_speech_label_writes_whole_file_as_negative_sample(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "noise.wav"
    _write_sample_source(source)

    result = service.save_no_speech_label(source, trim_model_precision="high")

    assert result["positive_saved"] == 0
    assert result["negative_saved"] == 1
    assert len(list((config.trim_sample_dir / "negative").glob("*.wav"))) == 1


def test_trim_sample_manifest_deduplicates_same_source_range_and_label(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "source.wav"
    _write_sample_source(source)

    first = service.save_trim_label(source, 400, 1200, trim_model_precision="high")
    second = service.save_trim_label(source, 400, 1200, trim_model_precision="high")

    assert first["positive_saved"] == 1
    assert second["positive_saved"] == 0
    assert second["negative_saved"] == 0
    assert len(list(config.trim_sample_dir.glob("*/*.wav"))) == 3


def test_negative_sample_min_duration_is_150ms(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "source.wav"
    _write_sample_source(source)

    result = service.save_trim_label(source, 180, 1200, trim_model_precision="high")

    assert result["positive_saved"] == 1
    assert result["negative_saved"] == 2
    assert any("_0_180_trimmed_before.wav" in path.name for path in (config.trim_sample_dir / "negative").glob("*.wav"))


def test_profile_enabled_only_when_guided_switch_and_counts_are_ready(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.trim_sample_min_positive = 1
    config.trim_sample_min_negative = 1
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "source.wav"
    _write_sample_source(source)
    service.save_trim_label(source, 400, 1200, trim_model_precision="high")

    disabled_profile = service.load_profile_for_precision("high")
    config.trim_sample_guided_enabled = True
    enabled_profile = service.load_profile_for_precision("high")

    assert not disabled_profile.enabled
    assert enabled_profile.enabled
    assert enabled_profile.positive_count == 1
    assert enabled_profile.negative_count == 2
    assert (config.trim_sample_dir / "cache" / "features_v1.npz").exists()


def test_remove_trim_samples_deletes_files_manifest_records_and_cache(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.trim_sample_guided_enabled = True
    config.trim_sample_min_positive = 1
    config.trim_sample_min_negative = 1
    service = TrimSampleService(config, AudioService(config))
    source = tmp_path / "source.wav"
    _write_sample_source(source)
    service.save_trim_label(source, 400, 1200, trim_model_precision="high")
    service.load_profile_for_precision("high")
    assert (config.trim_sample_dir / "cache" / "features_v1.npz").exists()

    listed = service.list_samples()["samples"]
    positive = next(item for item in listed if item["label"] == "positive")
    positive_path = Path(positive["segment_path"])

    result = service.remove_samples([positive["sample_id"]])

    assert result["removed_count"] == 1
    assert result["deleted_file_count"] == 1
    assert result["positive_count"] == 0
    assert result["negative_count"] == 2
    assert not positive_path.exists()
    assert not (config.trim_sample_dir / "cache" / "features_v1.npz").exists()
    assert not (config.trim_sample_dir / "cache" / "profile_v1.json").exists()
    remaining_ids = {item["sample_id"] for item in service.list_samples()["samples"]}
    assert positive["sample_id"] not in remaining_ids
    manifest_ids = {
        json.loads(line)["sample_id"]
        for line in service.manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert positive["sample_id"] not in manifest_ids


def test_normal_precision_does_not_read_broken_trim_sample_manifest(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("trim-sample-normal"))
    state.config.trim_model_precision = "normal"
    state.config.trim_sample_guided_enabled = True
    state.trim_sample_service.ensure_directories()
    state.trim_sample_service.manifest_path.write_text("{not json", encoding="utf-8")

    status = state.trim_sample_status(load_profile=True)

    assert status["enabled"] is False
    assert status["cache_status"] == "skipped"


def test_trim_sample_guided_switch_is_saved_with_trim_settings(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("trim-sample-switch"))

    result = state.set_trim_margins(0, 0, trim_model_precision="high", trim_sample_guided_enabled=True)

    assert result["trim_sample_guided_enabled"] is True
    assert state.config.trim_sample_guided_enabled is True
    assert '"trim_sample_guided_enabled": true' in state.config.settings_path.read_text(encoding="utf-8")
