from __future__ import annotations

import sys
from pathlib import Path

from src.webapp.server import run_web_application


def resolve_resource_root() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resolve_work_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def main() -> int:
    resource_root = resolve_resource_root()
    work_root = resolve_work_root()
    return run_web_application(resource_root, work_root)


if __name__ == "__main__":
    raise SystemExit(main())
