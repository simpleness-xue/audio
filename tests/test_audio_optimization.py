import logging
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from src.domain.models import AppConfig, AudioMetadata, AudioTask, TrimSampleProfile
from src.services.audio_service import AudioService
from src.services.export_service import ExportService
from src.services.trim_sample_service import extract_trim_sample_features
from src.webapp.state import WebAppState


def _config(tmp_path: Path) -> AppConfig:
    return AppConfig.build(tmp_path, tmp_path)


def _write_tone(path: Path, *, sample_rate: int = 16000, seconds: float = 0.3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    timeline = np.linspace(0, seconds, int(sample_rate * seconds), endpoint=False)
    samples = 0.4 * np.sin(2 * np.pi * 440 * timeline)
    sf.write(path, samples.astype(np.float32), sample_rate)


def test_convert_to_standard_wav_is_8000hz_mono(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = AudioService(config)
    source = tmp_path / "source.wav"
    target = tmp_path / "target.wav"

    timeline = np.linspace(0, 0.25, int(16000 * 0.25), endpoint=False)
    mono = 0.4 * np.sin(2 * np.pi * 440 * timeline)
    stereo = np.column_stack([mono, mono])
    sf.write(source, stereo.astype(np.float32), 16000)

    metadata = service.convert_to_standard(source, target)

    assert metadata.sample_rate == 8000
    assert metadata.channels == 1
    assert target.exists()


def test_normal_precision_trim_removes_leading_and_trailing_silence(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.trim_model_precision = "normal"
    config.trim_lead_ms = 0
    config.trim_tail_ms = 0
    service = AudioService(config)
    source = tmp_path / "trim_source.wav"
    target = tmp_path / "trimmed.wav"

    sample_rate = 8000
    silence = np.zeros(int(sample_rate * 0.2), dtype=np.float32)
    timeline = np.linspace(0, 0.5, int(sample_rate * 0.5), endpoint=False)
    tone = (0.5 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    samples = np.concatenate([silence, tone, silence])
    sf.write(source, samples, sample_rate)

    start_ms, end_ms = service.detect_voice_region(source)
    metadata = service.trim_audio(source, target, start_ms, end_ms)

    assert 0 < start_ms < 300
    assert 600 < end_ms < 850
    assert metadata.duration_seconds < 0.9


def test_final_output_name_and_same_name_conflict_detection(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("test-state"))
    first = tmp_path / "A" / "recording.wav"
    second = tmp_path / "B" / "recording.wav"
    _write_tone(first)
    _write_tone(second)

    existing_paths: set[str] = set()
    state._handle_scan_path(first, existing_paths)
    state._handle_scan_path(second, existing_paths)
    snapshot = state.snapshot()

    assert [task["final_output_name"] for task in snapshot["tasks"]] == ["recording.wav", "recording.wav"]
    assert all(task["output_name_conflict"] for task in snapshot["tasks"])
    with pytest.raises(RuntimeError, match="同名输出冲突"):
        state.start_processing("convert", [])


def test_final_output_name_uses_source_stem_and_wav_suffix(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("test-output-name"))
    task = AudioTask(
        source_path=str(tmp_path / "customer_reply1.mp3"),
        file_name="customer_reply1.mp3",
        metadata=AudioMetadata(),
    )

    state._set_task_final_output(task, state._final_output_path_for_task(task))

    assert task.final_output_name == "customer_reply1.wav"


def test_export_report_contains_final_output_fields(tmp_path: Path) -> None:
    source = tmp_path / "input.wav"
    _write_tone(source)
    task = AudioTask(
        source_path=str(source),
        file_name="input.wav",
        metadata=AudioMetadata(duration_seconds=0.3, sample_rate=8000, channels=1, file_format="WAV"),
    )
    task.final_output_name = "input.wav"
    task.final_output_path = str(tmp_path / "输出结果" / "处理后结果" / "input.wav")
    task.processing_steps = ["转换", "智能裁剪"]
    task.trim_model_precision = "normal"

    report_path = tmp_path / "report.csv"
    ExportService().export_results([task], report_path)
    content = report_path.read_text(encoding="utf-8-sig")

    assert "最终输出文件名" in content
    assert "最终输出路径" in content
    assert "处理步骤" in content
    assert "input.wav" in content


def test_excel_template_missing_error_is_clear(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("test-excel"))
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"")
    state.excel_source_path = str(source)

    with pytest.raises(RuntimeError, match="QA 模板缺失"):
        state.start_excel_mapping()


def test_high_precision_vad_postprocess_drops_short_noise_pulses(tmp_path: Path) -> None:
    service = AudioService(_config(tmp_path))

    segments = service._postprocess_funasr_vad_segments(
        [(10, 90), (300, 470), (900, 1040)],
        min_span_ms=300,
    )

    assert segments == []


def test_primary_speech_selection_ignores_isolated_low_score_edges() -> None:
    selected = AudioService._select_primary_speech_segments(
        [
            (0, 260, 7.0),
            (2000, 2600, 30.0),
            (3200, 3700, 22.0),
            (6100, 6400, 8.0),
        ]
    )

    assert selected == [(2000, 2600), (3200, 3700)]


def test_batch_smart_noise_reduction_uses_converted_tasks(tmp_path: Path) -> None:
    state = WebAppState(_config(tmp_path), logging.getLogger("test-smart-noise-batch"))
    source = tmp_path / "source.wav"
    converted = tmp_path / "output" / "source.wav"
    _write_tone(source)
    _write_tone(converted)
    task = AudioTask(
        source_path=str(source),
        file_name="source.wav",
        metadata=AudioMetadata(duration_seconds=0.3, sample_rate=8000, channels=1, file_format="WAV"),
        converted_path=str(converted),
        final_output_name="source.wav",
        final_output_path=str(converted),
    )
    state.tasks[task.task_id] = task
    state.task_order.append(task.task_id)
    captured: dict[str, object] = {}

    def fake_start(tasks, *, status_text):
        captured["tasks"] = tasks
        captured["status_text"] = status_text

    state._start_smart_noise_reduction = fake_start  # type: ignore[method-assign]

    state.start_smart_noise_reduction_batch([task.task_id])

    assert captured["tasks"] == [task]
    assert captured["status_text"] == "批量智能降噪中"


def test_smart_reduce_noise_reduces_noise_without_muting_profile_like_speech(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = AudioService(config)
    sample_rate = 8000
    rng = np.random.default_rng(21)

    lead_noise = (0.055 * rng.normal(size=int(sample_rate * 0.45))).astype(np.float32)
    timeline = np.linspace(0, 0.8, int(sample_rate * 0.8), endpoint=False)
    clean_speech = (0.25 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    speech_with_noise = clean_speech + (0.045 * rng.normal(size=clean_speech.size)).astype(np.float32)
    tail_noise = (0.055 * rng.normal(size=int(sample_rate * 0.45))).astype(np.float32)
    source_samples = np.concatenate([lead_noise, speech_with_noise, tail_noise])

    positive_array = np.vstack([extract_trim_sample_features(clean_speech[: int(sample_rate * 0.4)], sample_rate)])
    negative_array = np.vstack([extract_trim_sample_features(lead_noise, sample_rate)])
    all_features = np.vstack([positive_array, negative_array])
    feature_mean = all_features.mean(axis=0)
    feature_std = all_features.std(axis=0)
    feature_std = np.where(np.abs(feature_std) < 1e-6, 1.0, feature_std)
    positive_vectors = (positive_array - feature_mean) / feature_std
    negative_vectors = (negative_array - feature_mean) / feature_std
    profile = TrimSampleProfile(
        enabled=True,
        positive_count=1,
        negative_count=1,
        positive_center=positive_vectors.mean(axis=0),
        negative_center=negative_vectors.mean(axis=0),
        positive_vectors=positive_vectors,
        negative_vectors=negative_vectors,
        feature_mean=feature_mean,
        feature_std=feature_std,
    )

    source = tmp_path / "noisy.wav"
    target = tmp_path / "smart_denoised.wav"
    sf.write(source, np.clip(source_samples, -1.0, 1.0), sample_rate)

    metadata = service.smart_reduce_noise(source, target, sample_profile=profile)
    cleaned, cleaned_rate = service.load_audio(target)
    cleaned_mono = cleaned[:, 0]
    lead_len = len(lead_noise)
    speech_start = lead_len
    speech_end = speech_start + len(speech_with_noise)

    before_noise_rms = float(np.sqrt(np.mean(lead_noise * lead_noise)))
    after_noise_rms = float(np.sqrt(np.mean(cleaned_mono[:lead_len] * cleaned_mono[:lead_len])))
    before_speech_rms = float(np.sqrt(np.mean(speech_with_noise * speech_with_noise)))
    after_speech_rms = float(np.sqrt(np.mean(cleaned_mono[speech_start:speech_end] ** 2)))

    assert metadata.sample_rate == sample_rate
    assert cleaned_rate == sample_rate
    assert target.exists()
    assert after_noise_rms < before_noise_rms * 0.82
    assert after_speech_rms > before_speech_rms * 0.35
