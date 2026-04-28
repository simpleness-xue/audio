from __future__ import annotations

import re
import unicodedata


SYMBOL_PATTERN = re.compile("[^0-9A-Za-z_\u4e00-\u9fff]+", re.UNICODE)
SPACE_PATTERN = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    if text is None:
        return ""
    normalized = unicodedata.normalize("NFKC", str(text)).strip()
    normalized = SYMBOL_PATTERN.sub("", normalized)
    normalized = SPACE_PATTERN.sub("", normalized)
    return normalized.lower()


def clean_recognition_text(text: str) -> str:
    if text is None:
        return ""
    return SPACE_PATTERN.sub("", str(text)).strip()
