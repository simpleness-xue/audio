from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

from src.services.excel_mapping_service import (
    CUSTOMER_SPEECH_KEYWORDS,
    FLOW_MODULE_KEYWORDS,
    FLOW_OUTPUT_COLUMN_PREFIX,
    QA_OUTPUT_COLUMN_PREFIX,
    QUESTION_KEYWORDS,
    RECORDING_NO_KEYWORDS,
    ExcelMappingService,
)


class _FakeXlsCell:
    def __init__(self, value: Any, ctype: int) -> None:
        self.value = value
        self.ctype = ctype


class _FakeXlsSheet:
    def __init__(self, name: str, rows: list[list[Any]], xlrd_module: Any) -> None:
        self.name = name
        self._rows = rows
        self._xlrd = xlrd_module
        self.nrows = len(rows)
        self.ncols = max((len(row) for row in rows), default=0)

    def cell(self, row_index: int, column_index: int) -> _FakeXlsCell:
        value = None
        if row_index < len(self._rows) and column_index < len(self._rows[row_index]):
            value = self._rows[row_index][column_index]
        if value is None:
            return _FakeXlsCell("", self._xlrd.XL_CELL_EMPTY)
        if isinstance(value, bool):
            return _FakeXlsCell(float(value), self._xlrd.XL_CELL_BOOLEAN)
        if isinstance(value, (int, float)):
            return _FakeXlsCell(float(value), self._xlrd.XL_CELL_NUMBER)
        return _FakeXlsCell(str(value), self._xlrd.XL_CELL_TEXT)


class _FakeXlsBook:
    datemode = 0

    def __init__(self, sheets: list[_FakeXlsSheet]) -> None:
        self._sheets = sheets
        self.nsheets = len(sheets)

    def sheet_by_index(self, index: int) -> _FakeXlsSheet:
        return self._sheets[index]


def _install_fake_xlrd(monkeypatch, rows: list[list[Any]]) -> None:
    fake_xlrd = types.SimpleNamespace(
        XL_CELL_EMPTY=0,
        XL_CELL_TEXT=1,
        XL_CELL_NUMBER=2,
        XL_CELL_DATE=3,
        XL_CELL_BOOLEAN=4,
        XL_CELL_ERROR=5,
        XL_CELL_BLANK=6,
        xldate_as_datetime=lambda value, datemode: value,
    )

    def open_workbook(path: str, formatting_info: bool = False) -> _FakeXlsBook:
        sheet = _FakeXlsSheet("话术内容", rows, fake_xlrd)
        return _FakeXlsBook([sheet])

    fake_xlrd.open_workbook = open_workbook
    monkeypatch.setitem(sys.modules, "xlrd", fake_xlrd)


def _save_import_template(path: Path) -> None:
    workbook = Workbook()
    first = workbook.active
    first.title = "流程一"
    first.append([FLOW_MODULE_KEYWORDS[0], FLOW_OUTPUT_COLUMN_PREFIX])
    first.append(["模块A", ""])
    second = workbook.create_sheet("流程二")
    second.append([FLOW_MODULE_KEYWORDS[0], FLOW_OUTPUT_COLUMN_PREFIX])
    second.append(["模块B", ""])
    workbook.save(path)


def _save_qa_template(path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "QA"
    worksheet.append([QUESTION_KEYWORDS[0], QA_OUTPUT_COLUMN_PREFIX])
    worksheet.append(["问题A", ""])
    workbook.save(path)


def _save_source_with_ending_phrases(path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "话术内容"
    worksheet.append([QUESTION_KEYWORDS[0], RECORDING_NO_KEYWORDS[0], CUSTOMER_SPEECH_KEYWORDS[0]])
    worksheet.append(["非检测项19", 19, "好的，那我们再见。"])
    worksheet.append(["检测项20", 20, "好的，那我们再见。"])
    worksheet.append(["检测项25", 25, "我们先加好友继续沟通可以吗？"])
    worksheet.append(["检测项46", 46, "那先这样，拜拜（直接挂）"])
    worksheet.append(["非检测项53", 53, "那不好意思打扰您了，祝您生活愉快。"])
    worksheet.append(["检测项54", 54, "请稍后再联系（挂断）"])
    workbook.save(path)


def test_excel_mapping_accepts_legacy_xls_source(tmp_path: Path, monkeypatch) -> None:
    rows = [
        [FLOW_MODULE_KEYWORDS[0], RECORDING_NO_KEYWORDS[0], CUSTOMER_SPEECH_KEYWORDS[0]],
        ["模块A", 1, "话术A"],
        [QUESTION_KEYWORDS[0], RECORDING_NO_KEYWORDS[0], CUSTOMER_SPEECH_KEYWORDS[0]],
        ["问题A", 2, "答案A"],
    ]
    _install_fake_xlrd(monkeypatch, rows)

    source_path = tmp_path / "source.xls"
    source_path.write_bytes(b"legacy-xls-placeholder")
    import_template_path = tmp_path / "import_template.xlsx"
    qa_template_path = tmp_path / "qa_template.xlsx"
    output_dir = tmp_path / "out"
    _save_import_template(import_template_path)
    _save_qa_template(qa_template_path)

    result = ExcelMappingService().process(
        source_path,
        qa_template_path,
        import_template_path,
        output_dir,
        qa_template_label="通用",
    )

    import_output = load_workbook(result["import_output_path"], data_only=True)
    qa_output = load_workbook(result["qa_output_path"], data_only=True)
    assert import_output["流程一"].cell(row=2, column=2).value == "1话术A"
    assert qa_output["QA"].cell(row=2, column=2).value == "2答案A"
    assert result["source_sheet_name"] == "话术内容"


def test_general_template_reports_selected_ending_phrase_warnings(tmp_path: Path) -> None:
    source_path = tmp_path / "source.xlsx"
    import_template_path = tmp_path / "import_template.xlsx"
    qa_template_path = tmp_path / "qa_template.xlsx"
    output_dir = tmp_path / "out"
    _save_source_with_ending_phrases(source_path)
    _save_import_template(import_template_path)
    _save_qa_template(qa_template_path)

    result = ExcelMappingService().process(
        source_path,
        qa_template_path,
        import_template_path,
        output_dir,
        qa_template_label="通用",
    )

    warnings = result["ending_phrase_warnings"]
    assert [item["record_no"] for item in warnings] == ["20", "46", "54"]
    assert warnings[0]["matched_phrases"] == ["再见"]
    assert warnings[1]["matched_phrases"] == ["拜拜", "直接挂"]
    assert warnings[2]["matched_phrases"] == ["挂断"]

    non_general_result = ExcelMappingService().process(
        source_path,
        qa_template_path,
        import_template_path,
        output_dir,
        qa_template_label="法律",
    )
    assert non_general_result["ending_phrase_warnings"] == []
