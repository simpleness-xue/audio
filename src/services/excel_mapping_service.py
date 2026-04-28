from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path
import re
from typing import Any

from openpyxl import load_workbook
from openpyxl.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet


OPENPYXL_WORKBOOK_EXTENSIONS = {".xlsx", ".xlsm", ".xltx", ".xltm"}
LEGACY_WORKBOOK_EXTENSIONS = {".xls"}
SUPPORTED_WORKBOOK_EXTENSIONS = OPENPYXL_WORKBOOK_EXTENSIONS | LEGACY_WORKBOOK_EXTENSIONS
FLOW_MODULE_KEYWORDS = ("流程模块",)
QUESTION_KEYWORDS = ("问题名称", "问题")
CUSTOMER_SPEECH_KEYWORDS = (
    "客户话术",
    "客户回答",
    "客户回复",
    "话术填写",
    "回答填写",
    "回复填写",
    "填写列",
)
RECORDING_NO_KEYWORDS = ("录音编号", "编号")
FLOW_OUTPUT_COLUMN_PREFIX = "话术"
QA_OUTPUT_COLUMN_PREFIX = "回答文本"
OUTPUT_VARIANT_PATTERN = re.compile(r"^(话术|回答文本)\s*\d+$")
NUMBERED_VARIANT_PATTERN = re.compile(r"^(回答|话术)\s*[0-9一二三四五六七八九十]+$")
LABELED_VARIANT_SPLIT_PATTERN = re.compile(
    r"(?:^|[\r\n]+)\s*(?=(?:回答|话术)\s*[0-9一二三四五六七八九十]+\s*[：:])"
)
ROW_FORMULA_PATTERN = re.compile(r"=\s*ROW\(\)\s*([+-])?\s*(\d+)?\s*$", re.IGNORECASE)
GENERAL_TEMPLATE_KEYWORD = "通用"
ENDING_CHECK_RECORD_NUMBERS = {20, 25, 34, 37, 40, 46}
ENDING_CHECK_MIN_RECORD_NUMBER = 54
ENDING_PHRASES = ("谢谢", "生活愉快", "再见", "拜拜", "挂断", "直接挂", "挂机")


class ExcelMappingService:
    def process(
        self,
        source_workbook_path: Path,
        qa_template_path: Path,
        import_template_path: Path,
        output_dir: Path,
        *,
        qa_template_label: str = "",
    ) -> dict[str, Any]:
        source_workbook_path = source_workbook_path.expanduser().resolve()
        qa_template_path = qa_template_path.expanduser().resolve()
        import_template_path = import_template_path.expanduser().resolve()
        output_dir = output_dir.expanduser().resolve()

        if not source_workbook_path.exists():
            raise RuntimeError(f"源话术工作簿不存在：{source_workbook_path}")
        if not qa_template_path.exists():
            raise RuntimeError(f"QA 模板工作簿不存在：{qa_template_path}")
        if not import_template_path.exists():
            raise RuntimeError(f"导入话术模板工作簿不存在：{import_template_path}")

        output_dir.mkdir(parents=True, exist_ok=True)

        source_formula_book = self._load_workbook_for_read(source_workbook_path, data_only=False)
        source_value_book = self._load_workbook_for_read(source_workbook_path, data_only=True)
        qa_template_book = self._load_workbook_for_read(qa_template_path)
        import_template_book = self._load_workbook_for_read(import_template_path)

        source_sheet_name = self._detect_source_sheet_name(source_value_book)
        source_formula_sheet = source_formula_book[source_sheet_name]
        source_value_sheet = source_value_book[source_sheet_name]
        source_payload = self._extract_source_payload(
            source_formula_sheet,
            source_value_sheet,
            check_ending_phrases=self._is_general_template(qa_template_label),
        )

        import_result = self._fill_import_template(import_template_book, source_payload["flow_sections"])
        qa_result = self._fill_qa_template(qa_template_book, source_payload["qa_map"])

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        base_name = self._safe_stem(source_workbook_path.stem)
        qa_label_suffix = f"_{self._safe_stem(qa_template_label)}" if qa_template_label else ""
        import_output_path = output_dir / f"{base_name}_导入话术模板_{timestamp}.xlsx"
        qa_output_path = output_dir / f"{base_name}_QA表{qa_label_suffix}_{timestamp}.xlsx"

        import_template_book.save(import_output_path)
        qa_template_book.save(qa_output_path)

        return {
            "source_sheet_name": source_sheet_name,
            "qa_template_label": qa_template_label,
            "source_summary": {
                "flow_sections": [
                    {
                        "section_index": index,
                        "entry_count": len(section_entries),
                        "variant_count": sum(len(entry["values"]) for entry in section_entries),
                    }
                    for index, section_entries in enumerate(source_payload["flow_sections"])
                ],
                "qa_entry_count": len(source_payload["qa_map"]),
                "qa_variant_count": sum(len(values) for values in source_payload["qa_map"].values()),
            },
            "import_output_path": str(import_output_path),
            "qa_output_path": str(qa_output_path),
            "ending_phrase_warnings": source_payload["ending_phrase_warnings"],
            "import_result": import_result,
            "qa_result": qa_result,
        }

    def _load_workbook_for_read(self, workbook_path: Path, *, data_only: bool = True) -> Workbook:
        suffix = workbook_path.suffix.lower()
        if suffix in OPENPYXL_WORKBOOK_EXTENSIONS:
            return load_workbook(workbook_path, data_only=data_only)
        if suffix in LEGACY_WORKBOOK_EXTENSIONS:
            return self._load_legacy_xls_workbook(workbook_path)
        supported = "、".join(sorted(SUPPORTED_WORKBOOK_EXTENSIONS))
        raise RuntimeError(f"不支持的 Excel 格式：{workbook_path.suffix or '无扩展名'}。支持格式：{supported}")

    def _load_legacy_xls_workbook(self, workbook_path: Path) -> Workbook:
        try:
            import xlrd
        except ImportError as exc:
            raise RuntimeError("当前环境缺少 xlrd，无法读取 .xls 旧版 Excel 文件。") from exc

        try:
            xls_book = xlrd.open_workbook(str(workbook_path), formatting_info=False)
        except Exception as exc:
            raise RuntimeError(f"读取 .xls 工作簿失败：{workbook_path}") from exc

        workbook = Workbook()
        default_sheet = workbook.active
        workbook.remove(default_sheet)

        used_titles: set[str] = set()
        for sheet_index in range(int(getattr(xls_book, "nsheets", 0))):
            xls_sheet = xls_book.sheet_by_index(sheet_index)
            worksheet = workbook.create_sheet(self._safe_sheet_title(str(xls_sheet.name), used_titles))
            for row_index in range(int(getattr(xls_sheet, "nrows", 0))):
                for column_index in range(int(getattr(xls_sheet, "ncols", 0))):
                    value = self._legacy_xls_cell_value(xlrd, xls_book, xls_sheet, row_index, column_index)
                    if value is not None:
                        worksheet.cell(row=row_index + 1, column=column_index + 1).value = value

        if not workbook.worksheets:
            workbook.create_sheet("Sheet1")
        return workbook

    def _legacy_xls_cell_value(
        self,
        xlrd_module: Any,
        xls_book: Any,
        xls_sheet: Any,
        row_index: int,
        column_index: int,
    ) -> Any:
        cell = xls_sheet.cell(row_index, column_index)
        cell_type = getattr(cell, "ctype", None)
        value = getattr(cell, "value", None)
        if cell_type in {
            getattr(xlrd_module, "XL_CELL_EMPTY", 0),
            getattr(xlrd_module, "XL_CELL_BLANK", 6),
        }:
            return None
        if cell_type == getattr(xlrd_module, "XL_CELL_DATE", 3):
            try:
                return xlrd_module.xldate_as_datetime(value, int(getattr(xls_book, "datemode", 0)))
            except Exception:
                return value
        if cell_type == getattr(xlrd_module, "XL_CELL_BOOLEAN", 4):
            return bool(value)
        if cell_type == getattr(xlrd_module, "XL_CELL_ERROR", 5):
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    def _safe_sheet_title(self, title: str, used_titles: set[str]) -> str:
        cleaned = re.sub(r"[\[\]:*?/\\]+", "_", title).strip() or "Sheet"
        cleaned = cleaned[:31] or "Sheet"
        candidate = cleaned
        index = 2
        while candidate in used_titles:
            suffix = f"_{index}"
            candidate = f"{cleaned[:31 - len(suffix)]}{suffix}"
            index += 1
        used_titles.add(candidate)
        return candidate

    def _detect_source_sheet_name(self, workbook: Workbook) -> str:
        best_name = ""
        best_score = -1
        for sheet_name in workbook.sheetnames:
            worksheet = workbook[sheet_name]
            score = 0
            if "话术内容" in sheet_name:
                score += 10
            for row_index in range(1, min(worksheet.max_row, 40) + 1):
                row_texts = self._row_texts(worksheet, row_index, max_columns=10)
                if "流程模块" in row_texts:
                    score += 4
                if any("客户话术" in text for text in row_texts):
                    score += 5
                if "问题" in row_texts or "问题名称" in row_texts:
                    score += 4
                if any("知识库" in text for text in row_texts):
                    score += 2
                if "录音编号" in row_texts or "编号" in row_texts:
                    score += 1
            if score > best_score:
                best_score = score
                best_name = sheet_name
        if not best_name:
            raise RuntimeError("未能识别源话术工作表。")
        return best_name

    def _extract_source_payload(
        self,
        formula_sheet: Worksheet,
        value_sheet: Worksheet,
        *,
        check_ending_phrases: bool = False,
    ) -> dict[str, Any]:
        flow_sections: list[list[dict[str, Any]]] = [[], []]
        qa_map: dict[str, list[str]] = defaultdict(list)
        ending_phrase_warnings: list[dict[str, Any]] = []

        active_mode = ""
        active_flow_section = 0
        flow_header: dict[str, Any] | None = None
        qa_header: dict[str, Any] | None = None

        max_row = max(formula_sheet.max_row, value_sheet.max_row)
        for row_index in range(1, max_row + 1):
            row_texts = self._row_texts(value_sheet, row_index, max_columns=12)
            non_empty_texts = [text for text in row_texts if text]
            if not non_empty_texts:
                continue

            first_text = non_empty_texts[0]
            if first_text == "含糊话术" and len(non_empty_texts) == 1:
                active_flow_section = 1
                active_mode = ""
                continue
            if first_text.startswith("知识库"):
                active_mode = ""

            candidate_flow_header = self._detect_flow_header(row_texts)
            if candidate_flow_header is not None:
                flow_header = candidate_flow_header
                active_mode = "flow"
                continue

            candidate_qa_header = self._detect_qa_header(row_texts)
            if candidate_qa_header is not None:
                qa_header = candidate_qa_header
                active_mode = "qa"
                continue

            if active_mode == "flow" and flow_header is not None:
                module_name = self._cell_text(value_sheet.cell(row=row_index, column=flow_header["module_col"]).value)
                if not module_name or module_name == "流程模块":
                    continue
                record_no = self._resolve_recording_number(
                    value_sheet.cell(row=row_index, column=flow_header["recording_col"]).value
                    if flow_header.get("recording_col")
                    else None,
                    formula_sheet.cell(row=row_index, column=flow_header["recording_col"]).value
                    if flow_header.get("recording_col")
                    else None,
                    row_index,
                )
                customer_text = self._resolve_primary_text(value_sheet, row_index, flow_header)
                variants = self._extract_variants(customer_text, value_sheet, row_index, flow_header)
                if check_ending_phrases:
                    ending_phrase_warnings.extend(
                        self._build_ending_phrase_warnings(
                            record_no,
                            row_index,
                            module_name,
                            "流程话术",
                            variants,
                        )
                    )
                prefixed_variants = self._prefix_variants(record_no, variants)
                if not prefixed_variants:
                    continue
                flow_sections[active_flow_section].append(
                    {
                        "module_name": module_name,
                        "values": prefixed_variants,
                    }
                )
                continue

            if active_mode == "qa" and qa_header is not None:
                question_name = self._cell_text(value_sheet.cell(row=row_index, column=qa_header["question_col"]).value)
                if not question_name or question_name in {"问题", "问题名称"}:
                    continue
                record_no = self._resolve_recording_number(
                    value_sheet.cell(row=row_index, column=qa_header["recording_col"]).value
                    if qa_header.get("recording_col")
                    else None,
                    formula_sheet.cell(row=row_index, column=qa_header["recording_col"]).value
                    if qa_header.get("recording_col")
                    else None,
                    row_index,
                )
                customer_text = self._resolve_primary_text(value_sheet, row_index, qa_header)
                variants = self._extract_variants(customer_text, value_sheet, row_index, qa_header)
                if not variants:
                    continue
                if check_ending_phrases:
                    ending_phrase_warnings.extend(
                        self._build_ending_phrase_warnings(
                            record_no,
                            row_index,
                            question_name,
                            "QA话术",
                            variants,
                        )
                    )
                self._append_prefixed_variants(qa_map, question_name, record_no, variants)

        return {
            "flow_sections": flow_sections,
            "qa_map": dict(qa_map),
            "ending_phrase_warnings": ending_phrase_warnings,
        }

    def _fill_import_template(
        self,
        workbook: Workbook,
        flow_sections: list[list[dict[str, Any]]],
    ) -> dict[str, Any]:
        target_sheets = workbook.worksheets[:2]
        if len(target_sheets) < 2:
            raise RuntimeError("导入话术模板工作簿至少需要两个工作表。")

        sheet_results = []
        for index, worksheet in enumerate(target_sheets):
            header = self._detect_import_template_header(worksheet)
            source_entries = flow_sections[index] if index < len(flow_sections) else []
            sheet_results.append(self._apply_ordered_mapping_to_sheet(worksheet, header, source_entries))
        return {
            "sheet_results": sheet_results,
            "target_sheet_names": [worksheet.title for worksheet in target_sheets],
        }

    def _fill_qa_template(self, workbook: Workbook, qa_map: dict[str, list[str]]) -> dict[str, Any]:
        if not workbook.worksheets:
            raise RuntimeError("QA 模板工作簿没有可用工作表。")
        worksheet = workbook.worksheets[0]
        header = self._detect_qa_template_header(worksheet)
        return self._apply_mapping_to_sheet(worksheet, header, qa_map)

    def _apply_mapping_to_sheet(
        self,
        worksheet: Worksheet,
        header: dict[str, Any],
        source_map: dict[str, list[str]],
    ) -> dict[str, Any]:
        matched_keys: set[str] = set()
        matched_rows = 0
        truncated_items = 0
        key_col = int(header["key_col"])
        value_cols = list(header["value_cols"])

        for row_index in range(int(header["header_row"]) + 1, worksheet.max_row + 1):
            key_text = self._cell_text(worksheet.cell(row=row_index, column=key_col).value)
            if not key_text:
                continue
            values = source_map.get(key_text)
            if not values:
                continue

            matched_rows += 1
            matched_keys.add(key_text)
            for column_index, value in zip(value_cols, values):
                worksheet.cell(row=row_index, column=column_index).value = value
            for column_index in value_cols[len(values):]:
                worksheet.cell(row=row_index, column=column_index).value = None
            if len(values) > len(value_cols):
                truncated_items += len(values) - len(value_cols)

        unmatched_keys = [key for key in source_map.keys() if key not in matched_keys]
        return {
            "sheet_name": worksheet.title,
            "matched_rows": matched_rows,
            "matched_keys": len(matched_keys),
            "unmatched_keys": unmatched_keys,
            "truncated_items": truncated_items,
        }

    def _apply_ordered_mapping_to_sheet(
        self,
        worksheet: Worksheet,
        header: dict[str, Any],
        source_entries: list[dict[str, Any]],
    ) -> dict[str, Any]:
        value_cols = list(header["value_cols"])
        target_rows = self._collect_ordered_target_rows(
            worksheet,
            header_row=int(header["header_row"]),
            key_col=int(header["key_col"]),
        )

        matched_count = 0
        truncated_items = 0
        for row_index, entry in zip(target_rows, source_entries):
            values = []
            for raw_value in entry.get("values", []):
                value = self._cell_text(raw_value)
                if value:
                    values.append(value)
            if not values:
                continue
            matched_count += 1
            for column_index, value in zip(value_cols, values):
                worksheet.cell(row=row_index, column=column_index).value = value
            for column_index in value_cols[len(values):]:
                worksheet.cell(row=row_index, column=column_index).value = None
            if len(values) > len(value_cols):
                truncated_items += len(values) - len(value_cols)

        unmatched_keys = []
        for index, entry in enumerate(source_entries[len(target_rows):], start=len(target_rows) + 1):
            module_name = self._cell_text(entry.get("module_name"))
            unmatched_keys.append(module_name or f"第{index}项")

        return {
            "sheet_name": worksheet.title,
            "matched_rows": matched_count,
            "matched_keys": matched_count,
            "unmatched_keys": unmatched_keys,
            "truncated_items": truncated_items,
        }

    def _collect_ordered_target_rows(
        self,
        worksheet: Worksheet,
        *,
        header_row: int,
        key_col: int,
    ) -> list[int]:
        rows: list[int] = []
        for row_index in range(header_row + 1, worksheet.max_row + 1):
            key_text = self._cell_text(worksheet.cell(row=row_index, column=key_col).value)
            if not key_text:
                if rows:
                    break
                continue
            if key_text.startswith("说明"):
                break
            rows.append(row_index)
        return rows

    def _detect_flow_header(self, row_texts: list[str]) -> dict[str, Any] | None:
        module_col = self._find_header_col(row_texts, FLOW_MODULE_KEYWORDS)
        customer_col = self._find_header_col(row_texts, CUSTOMER_SPEECH_KEYWORDS)
        recording_col = self._find_header_col(row_texts, ("录音编号", "编号"))

        if module_col is None:
            return None
        if customer_col is None and recording_col is not None and recording_col + 1 <= len(row_texts):
            customer_col = recording_col + 1
        if recording_col is None and customer_col is not None and customer_col > module_col:
            recording_col = customer_col - 1
        if customer_col is None:
            return None

        variant_cols = self._find_variant_cols(row_texts)
        return {
            "module_col": module_col,
            "recording_col": recording_col,
            "customer_col": customer_col,
            "variant_cols": variant_cols,
        }

    def _detect_qa_header(self, row_texts: list[str]) -> dict[str, Any] | None:
        question_col = self._find_header_col(row_texts, QUESTION_KEYWORDS)
        customer_col = self._find_header_col(row_texts, CUSTOMER_SPEECH_KEYWORDS)
        recording_col = self._find_header_col(row_texts, RECORDING_NO_KEYWORDS)
        if question_col is None:
            return None
        if customer_col is None and recording_col is not None and recording_col + 1 <= len(row_texts):
            customer_col = recording_col + 1
        if customer_col is None:
            return None
        variant_cols = self._find_variant_cols(row_texts)
        return {
            "question_col": question_col,
            "recording_col": recording_col,
            "customer_col": customer_col,
            "variant_cols": variant_cols,
        }

    def _detect_import_template_header(self, worksheet: Worksheet) -> dict[str, Any]:
        for row_index in range(1, min(worksheet.max_row, 20) + 1):
            row_texts = self._row_texts(worksheet, row_index, max_columns=12)
            key_col = self._find_header_col(row_texts, FLOW_MODULE_KEYWORDS)
            value_cols = self._find_output_cols(row_texts, FLOW_OUTPUT_COLUMN_PREFIX)
            if key_col is not None and value_cols:
                return {
                    "header_row": row_index,
                    "key_col": key_col,
                    "value_cols": value_cols,
                }
        raise RuntimeError(f"未在工作表 {worksheet.title} 中找到导入话术模板表头。")

    def _detect_qa_template_header(self, worksheet: Worksheet) -> dict[str, Any]:
        for row_index in range(1, min(worksheet.max_row, 20) + 1):
            row_texts = self._row_texts(worksheet, row_index, max_columns=12)
            key_col = self._find_header_col(row_texts, QUESTION_KEYWORDS)
            value_cols = self._find_output_cols(row_texts, QA_OUTPUT_COLUMN_PREFIX)
            if key_col is not None and value_cols:
                return {
                    "header_row": row_index,
                    "key_col": key_col,
                    "value_cols": value_cols,
                }
        raise RuntimeError(f"未在工作表 {worksheet.title} 中找到 QA 模板表头。")

    def _find_header_col(self, row_texts: list[str], keywords: tuple[str, ...]) -> int | None:
        for index, text in enumerate(row_texts, start=1):
            if not text:
                continue
            if any(keyword in text for keyword in keywords):
                return index
        return None

    def _find_variant_cols(self, row_texts: list[str]) -> list[int]:
        cols = []
        for index, text in enumerate(row_texts, start=1):
            normalized = text.replace(" ", "")
            if NUMBERED_VARIANT_PATTERN.match(normalized):
                cols.append(index)
        return cols

    def _find_output_cols(self, row_texts: list[str], prefix: str) -> list[int]:
        cols = []
        for index, text in enumerate(row_texts, start=1):
            normalized = text.replace(" ", "")
            if normalized.startswith(prefix) and (OUTPUT_VARIANT_PATTERN.match(normalized) or normalized == prefix):
                cols.append(index)
        return cols

    def _resolve_primary_text(
        self,
        worksheet: Worksheet,
        row_index: int,
        header: dict[str, Any],
    ) -> str:
        customer_col = header.get("customer_col")
        if customer_col is None:
            return ""
        return self._cell_text(worksheet.cell(row=row_index, column=int(customer_col)).value)

    def _extract_variants(
        self,
        customer_text: str,
        worksheet: Worksheet,
        row_index: int,
        header: dict[str, Any],
    ) -> list[str]:
        if customer_text:
            labeled_variants = self._split_labeled_variants(customer_text)
            if labeled_variants:
                return labeled_variants
            return [customer_text]
        return []

    def _split_labeled_variants(self, text: str) -> list[str]:
        if not re.search(r"(回答|话术)\s*[0-9一二三四五六七八九十]+\s*[：:]", text):
            return []
        variants = []
        for piece in LABELED_VARIANT_SPLIT_PATTERN.split(text):
            cleaned = re.sub(r"^(回答|话术)\s*[0-9一二三四五六七八九十]+\s*[：:]\s*", "", piece.strip())
            if cleaned:
                variants.append(cleaned)
        return variants

    def _append_prefixed_variants(
        self,
        target_map: dict[str, list[str]],
        key: str,
        record_no: str,
        variants: list[str],
    ) -> None:
        normalized_key = self._cell_text(key)
        if not normalized_key:
            return
        target_map.setdefault(normalized_key, []).extend(self._prefix_variants(record_no, variants))

    def _build_ending_phrase_warnings(
        self,
        record_no: str,
        row_index: int,
        item_name: str,
        category: str,
        variants: list[str],
    ) -> list[dict[str, Any]]:
        record_number = self._record_no_as_int(record_no)
        if record_number is None:
            return []
        if record_number not in ENDING_CHECK_RECORD_NUMBERS and record_number < ENDING_CHECK_MIN_RECORD_NUMBER:
            return []

        warnings: list[dict[str, Any]] = []
        for variant_index, variant in enumerate(variants, start=1):
            variant_text = self._cell_text(variant)
            matched_phrases = self._match_ending_phrases(variant_text)
            if not matched_phrases:
                continue
            warnings.append(
                {
                    "record_no": str(record_number),
                    "row_index": row_index,
                    "name": self._cell_text(item_name),
                    "category": category,
                    "variant_index": variant_index,
                    "matched_phrases": matched_phrases,
                    "text": variant_text,
                }
            )
        return warnings

    def _match_ending_phrases(self, text: str) -> list[str]:
        normalized_text = re.sub(r"\s+", "", self._cell_text(text))
        if not normalized_text:
            return []
        return [phrase for phrase in ENDING_PHRASES if phrase in normalized_text]

    def _record_no_as_int(self, record_no: str) -> int | None:
        text = self._cell_text(record_no)
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            match = re.search(r"\d+", text)
            if not match:
                return None
            return int(match.group(0))

    def _is_general_template(self, qa_template_label: str) -> bool:
        return GENERAL_TEMPLATE_KEYWORD in self._cell_text(qa_template_label)

    def _prefix_variants(self, record_no: str, variants: list[str]) -> list[str]:
        prefixed_variants: list[str] = []
        for variant in variants:
            cleaned_variant = self._cell_text(variant)
            if not cleaned_variant:
                continue
            prefixed_variants.append(f"{record_no}{cleaned_variant}" if record_no else cleaned_variant)
        return prefixed_variants

    def _resolve_recording_number(self, value_cell: Any, formula_cell: Any, row_index: int) -> str:
        direct_value = self._stringify_scalar(value_cell)
        if direct_value:
            return direct_value
        formula_text = self._cell_text(formula_cell)
        if formula_text.startswith("="):
            match = ROW_FORMULA_PATTERN.match(formula_text.replace("$", ""))
            if match:
                operator = match.group(1) or "+"
                delta = int(match.group(2) or 0)
                number = row_index - delta if operator == "-" else row_index + delta
                return str(number)
        return self._stringify_scalar(formula_cell)

    def _row_texts(self, worksheet: Worksheet, row_index: int, *, max_columns: int) -> list[str]:
        return [
            self._cell_text(worksheet.cell(row=row_index, column=column_index).value)
            for column_index in range(1, min(worksheet.max_column, max_columns) + 1)
        ]

    def _cell_text(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return str(value).strip()

    def _stringify_scalar(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, (int, float)):
            numeric = float(value)
            return str(int(numeric)) if numeric.is_integer() else str(numeric)
        return self._cell_text(value)

    def _safe_stem(self, name: str) -> str:
        cleaned = re.sub(r"[\\/:*?\"<>|]+", "_", name).strip()
        return cleaned or "话术结果"
