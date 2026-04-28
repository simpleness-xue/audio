from __future__ import annotations

from pathlib import Path
from tkinter import Tk, filedialog


AUDIO_DIALOG_FILTER = [
    (
        "音频文件",
        "*.wav *.mp3 *.flac *.m4a *.aac *.ogg *.wma *.opus *.amr *.aif *.aiff *.mp4",
    ),
    ("所有文件", "*.*"),
]

EXCEL_DIALOG_FILTER = [
    ("Excel 文件", "*.xlsx *.xlsm *.xltx *.xltm *.xls"),
    ("所有文件", "*.*"),
]


def _create_hidden_root() -> Tk:
    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    return root


def ask_open_files() -> list[str]:
    root = _create_hidden_root()
    try:
        files = filedialog.askopenfilenames(
            title="选择音频文件",
            filetypes=AUDIO_DIALOG_FILTER,
        )
        return [str(Path(path)) for path in files]
    finally:
        root.destroy()


def ask_open_excel_file(title: str = "选择 Excel 文件", initial_dir: str | None = None) -> str:
    root = _create_hidden_root()
    try:
        return str(
            filedialog.askopenfilename(
                title=title,
                initialdir=initial_dir or "",
                filetypes=EXCEL_DIALOG_FILTER,
            )
        )
    finally:
        root.destroy()


def ask_directory(title: str = "选择文件夹", initial_dir: str | None = None) -> str:
    root = _create_hidden_root()
    try:
        return str(
            filedialog.askdirectory(
                title=title,
                initialdir=initial_dir or "",
                mustexist=True,
            )
        )
    finally:
        root.destroy()


def ask_save_report(default_path: Path) -> str:
    root = _create_hidden_root()
    try:
        return str(
            filedialog.asksaveasfilename(
                title="导出结果",
                defaultextension=".xlsx",
                initialfile=default_path.name,
                initialdir=str(default_path.parent),
                filetypes=[
                    ("Excel 文件", "*.xlsx"),
                    ("CSV 文件", "*.csv"),
                ],
            )
        )
    finally:
        root.destroy()
