from pathlib import Path

import numpy as np

from src.domain.models import AppConfig, TrimSampleProfile
from src.services.audio_service import AudioService
from src.services.trim_sample_service import extract_trim_sample_features, score_trim_sample_audio


def _config(tmp_path: Path) -> AppConfig:
    config = AppConfig.build(tmp_path, tmp_path)
    config.trim_model_precision = "high"
    config.trim_detection_mode = "speech"
    return config


def test_high_precision_sample_profile_can_veto_negative_like_segment(tmp_path: Path) -> None:
    service = AudioService(_config(tmp_path))
    sample_rate = 8000
    timeline = np.linspace(0, 0.6, int(sample_rate * 0.6), endpoint=False)
    segment = (0.35 * np.sin(2 * np.pi * 110 * timeline)).astype(np.float32)
    feature = extract_trim_sample_features(segment, sample_rate)
    norm = float(np.linalg.norm(feature)) or 1.0
    profile = TrimSampleProfile(
        enabled=True,
        positive_count=10,
        negative_count=10,
        positive_center=-feature,
        negative_center=feature,
        feature_mean=np.zeros_like(feature),
        feature_std=np.ones_like(feature),
        sample_weight=0.35,
        negative_veto=True,
        negative_veto_margin=0.25,
    )
    assert norm > 0.0

    service._get_sensevoice_model = lambda: object()  # type: ignore[method-assign]
    service._sensevoice_decode_text = lambda _model, _samples, _rate: "你好"  # type: ignore[method-assign]

    kept = service._filter_segments_with_sensevoice(
        [(0, 600)],
        segment,
        segment,
        sample_rate,
        np.full(20, -80.0, dtype=np.float32),
        sample_profile=profile,
    )

    assert kept == []


def test_normal_precision_detect_voice_region_ignores_sample_profile(tmp_path: Path) -> None:
    config = AppConfig.build(tmp_path, tmp_path)
    config.trim_model_precision = "normal"
    service = AudioService(config)
    sample_rate = 8000
    silence = np.zeros(int(sample_rate * 0.2), dtype=np.float32)
    timeline = np.linspace(0, 0.5, int(sample_rate * 0.5), endpoint=False)
    tone = (0.45 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    source = tmp_path / "source.wav"
    import soundfile as sf

    sf.write(source, np.concatenate([silence, tone, silence]), sample_rate)

    profile = TrimSampleProfile(enabled=True)
    start_ms, end_ms = service.detect_voice_region(source, sample_profile=profile)

    assert 0 < start_ms < 300
    assert 600 < end_ms < 850


def test_sample_profile_uses_individual_vectors_for_diverse_negative_samples() -> None:
    sample_rate = 8000
    timeline = np.linspace(0, 0.4, int(sample_rate * 0.4), endpoint=False)
    speech = (0.35 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    silence = np.zeros_like(speech)
    pop = np.zeros_like(speech)
    pop[100:105] = 0.9
    pop[500:505] = -0.9
    rng = np.random.default_rng(7)
    noise = (0.04 * rng.normal(size=speech.size)).astype(np.float32)

    positive_array = np.vstack([extract_trim_sample_features(speech, sample_rate)])
    negative_array = np.vstack(
        [
            extract_trim_sample_features(silence, sample_rate),
            extract_trim_sample_features(pop, sample_rate),
            extract_trim_sample_features(noise, sample_rate),
        ]
    )
    all_features = np.vstack([positive_array, negative_array])
    feature_mean = all_features.mean(axis=0)
    feature_std = all_features.std(axis=0)
    feature_std = np.where(np.abs(feature_std) < 1e-6, 1.0, feature_std)
    positive_vectors = (positive_array - feature_mean) / feature_std
    negative_vectors = (negative_array - feature_mean) / feature_std

    center_profile = TrimSampleProfile(
        enabled=True,
        positive_center=positive_vectors.mean(axis=0),
        negative_center=negative_vectors.mean(axis=0),
        feature_mean=feature_mean,
        feature_std=feature_std,
    )
    vector_profile = TrimSampleProfile(
        enabled=True,
        positive_center=positive_vectors.mean(axis=0),
        negative_center=negative_vectors.mean(axis=0),
        positive_vectors=positive_vectors,
        negative_vectors=negative_vectors,
        feature_mean=feature_mean,
        feature_std=feature_std,
    )

    center_match = score_trim_sample_audio(pop, sample_rate, center_profile)
    vector_match = score_trim_sample_audio(pop, sample_rate, vector_profile)
    center_diff = center_match["negative_similarity"] - center_match["positive_similarity"]
    vector_diff = vector_match["negative_similarity"] - vector_match["positive_similarity"]

    assert center_diff < 0.25
    assert vector_diff >= 0.5


def test_sample_profile_refines_negative_like_trailing_edge(tmp_path: Path) -> None:
    service = AudioService(_config(tmp_path))
    sample_rate = 8000
    timeline = np.linspace(0, 1.0, int(sample_rate * 1.0), endpoint=False)
    speech_like = (0.35 * np.sin(2 * np.pi * 440 * timeline)).astype(np.float32)
    trailing_noise = np.zeros(int(sample_rate * 0.8), dtype=np.float32)
    samples = np.concatenate([speech_like, trailing_noise])

    positive_feature = extract_trim_sample_features(speech_like[: int(sample_rate * 0.4)], sample_rate)
    negative_feature = extract_trim_sample_features(trailing_noise[: int(sample_rate * 0.4)], sample_rate)
    feature_mean = np.vstack([positive_feature, negative_feature]).mean(axis=0)
    feature_std = np.vstack([positive_feature, negative_feature]).std(axis=0)
    feature_std = np.where(np.abs(feature_std) < 1e-6, 1.0, feature_std)
    profile = TrimSampleProfile(
        enabled=True,
        positive_count=10,
        negative_count=10,
        positive_center=(positive_feature - feature_mean) / feature_std,
        negative_center=(negative_feature - feature_mean) / feature_std,
        feature_mean=feature_mean,
        feature_std=feature_std,
        negative_veto_margin=0.25,
    )

    refined = service._refine_speech_boundaries_with_trim_samples(
        samples,
        sample_rate,
        (0, 1800),
        profile,
    )

    assert refined[0] == 0
    assert refined[1] < 1800
    assert refined[1] >= 1000
