from __future__ import annotations

import json
from pathlib import Path


REQUIRED_MODEL_RELATIVE_PATHS = [
    Path("deepfilternet") / "DeepFilterNet3",
    Path("speech_fsmn_vad_zh-cn-8k-common-onnx"),
    Path("SenseVoiceSmall"),
]

REQUIRED_FFMPEG_DLL_PATTERNS = [
    "avcodec-*.dll",
    "avformat-*.dll",
    "avutil-*.dll",
    "swresample-*.dll",
    "swscale-*.dll",
]


def has_any_file(path: Path) -> bool:
    return any(entry.is_file() for entry in path.rglob("*"))


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    models_dir = root / "models"
    ffmpeg_dir = root / "tools" / "ffmpeg"
    manifest_path = root / "bundle" / "runtime-manifest.json"

    errors: list[str] = []

    print(f"[verify] project root: {root}")

    for relative_path in REQUIRED_MODEL_RELATIVE_PATHS:
        model_path = models_dir / relative_path
        if not model_path.exists() or not model_path.is_dir() or not has_any_file(model_path):
            errors.append(f"missing model directory: {model_path}")
        else:
            print(f"[ok] model: {relative_path.as_posix()}")

    for binary_name in ("ffmpeg.exe", "ffprobe.exe"):
        binary_path = ffmpeg_dir / binary_name
        if not binary_path.exists() or not binary_path.is_file():
            errors.append(f"missing binary: {binary_path}")
        else:
            print(f"[ok] binary: {binary_name}")

    for pattern in REQUIRED_FFMPEG_DLL_PATTERNS:
        matches = list(ffmpeg_dir.glob(pattern))
        if not matches:
            errors.append(f"missing ffmpeg runtime dll pattern: {pattern}")
        else:
            print(f"[ok] runtime dll: {matches[0].name}")

    if not manifest_path.exists():
        errors.append(f"missing manifest: {manifest_path}")
    else:
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            print(f"[ok] manifest: {manifest_path}")
            print(f"[info] manifest created at: {payload.get('created_at_utc', '-')}")
        except Exception as exc:
            errors.append(f"invalid manifest JSON: {exc}")

    if errors:
        print("[error] runtime bundle check failed:")
        for error in errors:
            print(f"  - {error}")
        return 1

    print("[ok] runtime bundle is complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
