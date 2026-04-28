from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

COMMON_FFMPEG_DIRS = [
    Path(r"D:\installationSite\EVCapture"),
    Path(r"D:\installationSite\CapCut\6.9.0.2786"),
    Path(r"D:\installationSite\JianyingPro\10.3.0.13901"),
    Path(r"D:\installationSite\JianyingPro\9.6.0.13691"),
    Path(r"C:\Program Files\ffmpeg\bin"),
    Path(r"C:\Program Files (x86)\ffmpeg\bin"),
]


@dataclass
class CopiedItem:
    name: str
    source: str
    target: str
    size_bytes: int
    sha256: str


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def directory_size_bytes(path: Path) -> int:
    total = 0
    for file_path in path.rglob("*"):
        if file_path.is_file():
            total += file_path.stat().st_size
    return total


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def directory_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    file_paths = sorted([entry for entry in path.rglob("*") if entry.is_file()])
    for file_path in file_paths:
        rel = file_path.relative_to(path).as_posix().encode("utf-8")
        digest.update(rel)
        digest.update(file_sha256(file_path).encode("ascii"))
    return digest.hexdigest()


def locate_model(model_name: str, root: Path) -> Optional[Path]:
    candidates = [
        root / "models" / model_name,
        Path.home() / ".cache" / "modelscope" / "hub" / "models" / "iic" / model_name,
        Path.home() / ".modelscope" / "hub" / "models" / "iic" / model_name,
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    return None


def locate_deepfilter_model(root: Path) -> Optional[Path]:
    candidates = [
        root / "models" / "deepfilternet" / "DeepFilterNet3",
        root / "models" / "deepfilternet" / "DeepFilterNet2",
        root / "models" / "deepfilternet" / "DeepFilterNet",
        root / "models" / "DeepFilterNet3",
        root / "models" / "DeepFilterNet2",
        root / "models" / "DeepFilterNet",
    ]
    for candidate in candidates:
        if not candidate.exists() or not candidate.is_dir():
            continue
        if (candidate / "config.ini").exists() and (candidate / "checkpoints").is_dir():
            return candidate
    return None


def locate_fsmn_vad_model(root: Path) -> Optional[Path]:
    candidates = [
        root / "models" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        root / "models" / "damo" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        root / "models" / "funasr" / "speech_fsmn_vad_zh-cn-8k-common-onnx",
        root / "models" / "damo___speech_fsmn_vad_zh-cn-8k-common-onnx",
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir() and any(candidate.rglob("*.onnx")):
            return candidate
    return None


def locate_sensevoice_model(root: Path) -> Optional[Path]:
    candidates = [
        root / "models" / "SenseVoiceSmall",
        root / "models" / "SenseVoice-Small",
        root / "models" / "iic" / "SenseVoiceSmall",
        root / "models" / "funasr" / "SenseVoiceSmall",
        root / "models" / "iic___SenseVoiceSmall",
    ]
    for candidate in candidates:
        if not candidate.exists() or not candidate.is_dir():
            continue
        has_model = any(candidate.rglob("*.pt")) or any(candidate.rglob("*.bin")) or any(candidate.rglob("*.onnx"))
        if has_model:
            return candidate
    return None


def locate_rnnoise_model(root: Path) -> Optional[Path]:
    rnnoise_dir = root / "models" / "rnnoise"
    if not rnnoise_dir.exists() or not rnnoise_dir.is_dir():
        return None
    for model_path in sorted(rnnoise_dir.glob("*.rnnn")):
        if model_path.is_file():
            return model_path
    return None


def locate_binary(binary_name: str, root: Path) -> Optional[Path]:
    candidates = [
        root / "tools" / "ffmpeg" / binary_name,
        root / binary_name,
    ]
    candidates.extend(directory / binary_name for directory in COMMON_FFMPEG_DIRS)

    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate

    which_path = shutil.which(binary_name)
    if which_path:
        resolved = Path(which_path)
        if resolved.exists():
            return resolved
    return None


def is_binary_healthy(binary_path: Path) -> bool:
    try:
        result = subprocess.run(
            [str(binary_path), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
            cwd=str(binary_path.parent),
        )
    except Exception:
        return False
    return result.returncode == 0


def locate_ffmpeg_runtime_dir(root: Path) -> Optional[Path]:
    candidate_dirs = [
        root / "tools" / "ffmpeg",
        root,
        *COMMON_FFMPEG_DIRS,
    ]

    which_ffmpeg = shutil.which("ffmpeg.exe")
    which_ffprobe = shutil.which("ffprobe.exe")
    if which_ffmpeg and which_ffprobe:
        ffmpeg_parent = Path(which_ffmpeg).resolve().parent
        ffprobe_parent = Path(which_ffprobe).resolve().parent
        if ffmpeg_parent == ffprobe_parent:
            candidate_dirs.append(ffmpeg_parent)

    preferred_without_dlls: Optional[Path] = None
    for candidate_dir in candidate_dirs:
        ffmpeg_path = candidate_dir / "ffmpeg.exe"
        ffprobe_path = candidate_dir / "ffprobe.exe"
        if not ffmpeg_path.exists() or not ffprobe_path.exists():
            continue
        if not is_binary_healthy(ffmpeg_path) or not is_binary_healthy(ffprobe_path):
            continue
        has_runtime_dlls = any(candidate_dir.glob("*.dll"))
        if has_runtime_dlls:
            return candidate_dir
        if preferred_without_dlls is None:
            preferred_without_dlls = candidate_dir
    return preferred_without_dlls


def copy_model_to_project(src: Path, dst: Path) -> None:
    # copytree with dirs_exist_ok keeps incremental updates fast.
    if src.resolve() == dst.resolve():
        return
    shutil.copytree(src, dst, dirs_exist_ok=True)


def copy_file_to_project(src: Path, dst: Path) -> None:
    ensure_dir(dst.parent)
    if src.resolve() == dst.resolve():
        return
    shutil.copy2(src, dst)


def main() -> int:
    root = project_root()
    models_dir = root / "models"
    ffmpeg_dir = root / "tools" / "ffmpeg"
    manifest_dir = root / "bundle"
    ensure_dir(models_dir)
    ensure_dir(ffmpeg_dir)
    ensure_dir(manifest_dir)

    copied_models: list[CopiedItem] = []
    copied_optional_files: list[CopiedItem] = []

    deepfilter_source = locate_deepfilter_model(root)
    if deepfilter_source is None:
        print("[error] missing required enhancement model: DeepFilterNet")
        print("        expected under models/deepfilternet/DeepFilterNet3 or compatible directory")
        return 1

    deepfilter_target = models_dir / "deepfilternet" / deepfilter_source.name
    print(f"[prepare] model: {deepfilter_source.name}")
    print(f"          source -> {deepfilter_source}")
    print(f"          target -> {deepfilter_target}")
    copy_model_to_project(deepfilter_source, deepfilter_target)
    copied_models.append(
        CopiedItem(
            name=deepfilter_source.name,
            source=str(deepfilter_source),
            target=str(deepfilter_target),
            size_bytes=directory_size_bytes(deepfilter_target),
            sha256=directory_sha256(deepfilter_target),
        )
    )

    fsmn_vad_source = locate_fsmn_vad_model(root)
    if fsmn_vad_source is None:
        print("[error] missing required speech model: FSMN VAD")
        print("        expected under models/speech_fsmn_vad_zh-cn-8k-common-onnx or compatible directory")
        return 1

    fsmn_vad_target = models_dir / fsmn_vad_source.name
    print(f"[prepare] speech model: {fsmn_vad_source.name}")
    print(f"          source -> {fsmn_vad_source}")
    print(f"          target -> {fsmn_vad_target}")
    copy_model_to_project(fsmn_vad_source, fsmn_vad_target)
    copied_models.append(
        CopiedItem(
            name=fsmn_vad_source.name,
            source=str(fsmn_vad_source),
            target=str(fsmn_vad_target),
            size_bytes=directory_size_bytes(fsmn_vad_target),
            sha256=directory_sha256(fsmn_vad_target),
        )
    )

    sensevoice_source = locate_sensevoice_model(root)
    if sensevoice_source is None:
        print("[error] missing required speech model: SenseVoiceSmall")
        print("        expected under models/SenseVoiceSmall or compatible directory")
        return 1

    sensevoice_target = models_dir / sensevoice_source.name
    print(f"[prepare] speech model: {sensevoice_source.name}")
    print(f"          source -> {sensevoice_source}")
    print(f"          target -> {sensevoice_target}")
    copy_model_to_project(sensevoice_source, sensevoice_target)
    copied_models.append(
        CopiedItem(
            name=sensevoice_source.name,
            source=str(sensevoice_source),
            target=str(sensevoice_target),
            size_bytes=directory_size_bytes(sensevoice_target),
            sha256=directory_sha256(sensevoice_target),
        )
    )

    rnnoise_source = locate_rnnoise_model(root)
    if rnnoise_source is not None:
        rnnoise_target = models_dir / "rnnoise" / rnnoise_source.name
        print(f"[prepare] optional model: {rnnoise_source.name}")
        print(f"          source -> {rnnoise_source}")
        print(f"          target -> {rnnoise_target}")
        copy_file_to_project(rnnoise_source, rnnoise_target)
        copied_optional_files.append(
            CopiedItem(
                name=rnnoise_source.name,
                source=str(rnnoise_source),
                target=str(rnnoise_target),
                size_bytes=rnnoise_target.stat().st_size,
                sha256=file_sha256(rnnoise_target),
            )
        )
    else:
        print("[warn] optional RNNoise model not found; packaged app will still support DeepFilterNet")

    copied_binaries: list[CopiedItem] = []
    copied_runtime_files: list[CopiedItem] = []
    source_runtime_dir = locate_ffmpeg_runtime_dir(root)
    if source_runtime_dir is None:
        print("[error] missing required ffmpeg runtime directory")
        return 2

    print(f"[prepare] ffmpeg runtime dir: {source_runtime_dir}")
    for binary_name in ("ffmpeg.exe", "ffprobe.exe"):
        source_path = source_runtime_dir / binary_name
        target_path = ffmpeg_dir / binary_name
        print(f"[prepare] binary: {binary_name}")
        print(f"          source -> {source_path}")
        print(f"          target -> {target_path}")
        copy_file_to_project(source_path, target_path)
        copied_binaries.append(
            CopiedItem(
                name=binary_name,
                source=str(source_path),
                target=str(target_path),
                size_bytes=target_path.stat().st_size,
                sha256=file_sha256(target_path),
            )
        )

    for dll_path in sorted(source_runtime_dir.glob("*.dll")):
        target_path = ffmpeg_dir / dll_path.name
        copy_file_to_project(dll_path, target_path)
        copied_runtime_files.append(
            CopiedItem(
                name=dll_path.name,
                source=str(dll_path),
                target=str(target_path),
                size_bytes=target_path.stat().st_size,
                sha256=file_sha256(target_path),
            )
        )

    manifest = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "project_root": str(root),
        "models": [asdict(item) for item in copied_models],
        "optional_files": [asdict(item) for item in copied_optional_files],
        "binaries": [asdict(item) for item in copied_binaries],
        "runtime_files": [asdict(item) for item in copied_runtime_files],
    }
    manifest_path = manifest_dir / "runtime-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"[ok] runtime bundle prepared: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
