from __future__ import annotations

import sys


def main() -> int:
    from PyInstaller.__main__ import run

    if sys.platform.startswith("win"):
        from PyInstaller.building.api import EXE
        from PyInstaller.utils.win32 import icon, versioninfo, winmanifest, winresource

        # 某些 Windows 环境会在 bootloader 资源写入阶段锁住 exe，
        # 导致 EndUpdateResourceW 拒绝访问。兜底方案是跳过资源重写，
        # 保留默认 bootloader 资源，以换取稳定产出可运行包。
        winresource.remove_all_resources = lambda *args, **kwargs: None
        icon.CopyIcons = lambda *args, **kwargs: None
        versioninfo.write_version_info_to_executable = lambda *args, **kwargs: None
        winmanifest.write_manifest_to_executable = lambda *args, **kwargs: None
        EXE._copy_windows_resource = lambda self, *args, **kwargs: None
        print("[fallback] Windows resource patch enabled: skip icon/manifest/version embedding")

    run(sys.argv[1:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
