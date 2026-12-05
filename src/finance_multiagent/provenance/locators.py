"""Content positions supported by the evidence adapters and result reviewer."""
import re


def locates_content(locator):
    if not isinstance(locator, dict):
        return False
    for key, minimum in (("page", 1), ("start_page", 1), ("paragraph", 1), ("row", 0)):
        value = locator.get(key)
        if type(value) is int and value >= minimum:
            return True
    chunk = locator.get("chunk_id")
    if isinstance(chunk, str) and chunk.strip():
        return True
    sheet, cell = locator.get("sheet"), locator.get("cell")
    return bool(isinstance(sheet, str) and sheet.strip() and isinstance(cell, str)
                and re.fullmatch(r"[A-Za-z]+[1-9][0-9]*", cell))
