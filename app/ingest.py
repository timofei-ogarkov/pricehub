"""Чтение прайса (CSV или XLSX) и приведение колонок к полям PriceHub.

Результат: список строк с полями supplier_sku, price, currency в сыром виде
и номером строки, как его видит человек в Excel (заголовок обычно строка 1).
Проверки значений делает validate.py.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import PurePath

from openpyxl import load_workbook

FIELDS = ("supplier_sku", "price", "currency")
REQUIRED = ("supplier_sku", "price")
HEADER_SEARCH_ROWS = 10


class IngestError(Exception):
    """Файл нельзя обработать целиком (не тот формат, нет нужных колонок)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class RawRow:
    row_num: int
    supplier_sku: object
    price: object
    currency: object = None


@dataclass
class ParsedFile:
    rows: list[RawRow]
    column_map: dict[str, str]                 # поле -> исходное название колонки
    ignored_columns: list[str] = field(default_factory=list)
    header_row: int = 1


def normalize_header(value) -> str:
    """'  Цена ОПТ. ' -> 'цена опт'. Регистр, ё, пробелы и точка/двоеточие в конце не важны."""
    text = "" if value is None else str(value)
    text = text.replace(" ", " ").replace("ё", "е").replace("Ё", "Е").lower()
    text = re.sub(r"\s+", " ", text).strip()
    return text.rstrip(".:").strip()


def build_alias_index(aliases: dict[str, list[str]]) -> dict[str, str]:
    index: dict[str, str] = {}
    for canonical, names in aliases.items():
        if canonical not in FIELDS:
            raise ValueError(f"Неизвестное поле в column_aliases.yaml: {canonical}")
        for name in [canonical, *names]:
            key = normalize_header(name)
            if key in index and index[key] != canonical:
                raise ValueError(f"Синоним '{name}' указан для двух полей")
            index[key] = canonical
    return index


def map_columns(headers: list, alias_index: dict[str, str]) -> tuple[dict[str, int], list[str]]:
    """Возвращает (поле -> номер колонки, нераспознанные колонки)."""
    mapping: dict[str, int] = {}
    ignored: list[str] = []
    for i, header in enumerate(headers):
        key = normalize_header(header)
        if not key:
            continue
        canonical = alias_index.get(key)
        if canonical is None:
            ignored.append(str(header).strip())
            continue
        if canonical in mapping:
            raise IngestError(
                "AMBIGUOUS_COLUMN",
                f"Две колонки подходят под поле {canonical}: "
                f"'{headers[mapping[canonical]]}' и '{header}'. Уберите лишнюю или поправьте словарь синонимов.",
            )
        mapping[canonical] = i
    return mapping, ignored


def read_table(filename: str, content: bytes) -> list[tuple[int, list]]:
    """Читает файл в список (номер строки, ячейки). Номера строк с 1, как в Excel."""
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".csv":
        return _read_csv(content)
    if suffix == ".xlsx":
        return _read_xlsx(content)
    raise IngestError("UNSUPPORTED_FORMAT", f"Формат {suffix or 'без расширения'} не поддерживается, нужен CSV или XLSX")


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise IngestError("BAD_ENCODING", "Не удалось прочитать файл: ожидается кодировка UTF-8 или Windows-1251")


def _detect_delimiter(first_line: str) -> str:
    counts = {d: first_line.count(d) for d in (";", ",", "\t")}
    return max(counts, key=counts.get) if max(counts.values()) > 0 else ","


def _read_csv(content: bytes) -> list[tuple[int, list]]:
    text = _decode(content)
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_detect_delimiter(first_line))
    return [(reader.line_num, row) for row in reader]


def _read_xlsx(content: bytes) -> list[tuple[int, list]]:
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # битый zip, не xlsx и т.п.
        raise IngestError("BAD_FILE", f"Не удалось открыть XLSX: {exc}") from exc
    try:
        ws = wb.worksheets[0]
        return [(i, list(row)) for i, row in enumerate(ws.iter_rows(values_only=True), start=1)]
    finally:
        wb.close()


def _is_empty(cells: list) -> bool:
    return all(c is None or str(c).strip() == "" for c in cells)


def parse_file(filename: str, content: bytes, aliases: dict[str, list[str]]) -> ParsedFile:
    table = read_table(filename, content)
    alias_index = build_alias_index(aliases)

    # Заголовок ищем в первых строках: у некоторых поставщиков сверху название прайса.
    header_pos = None
    for pos, (_, cells) in enumerate(table[:HEADER_SEARCH_ROWS]):
        found = {alias_index.get(normalize_header(c)) for c in cells}
        if all(f in found for f in REQUIRED):
            header_pos = pos
            break
    if header_pos is None:
        raise IngestError(
            "MISSING_COLUMN",
            "Не найдены колонки с артикулом и ценой. Добавьте название колонки в config/column_aliases.yaml",
        )

    header_row_num, headers = table[header_pos]
    mapping, ignored = map_columns(headers, alias_index)

    def cell(cells: list, key: str):
        idx = mapping.get(key)
        return cells[idx] if idx is not None and idx < len(cells) else None

    rows = []
    for row_num, cells in table[header_pos + 1:]:
        if _is_empty(cells):
            continue
        rows.append(RawRow(row_num, cell(cells, "supplier_sku"), cell(cells, "price"), cell(cells, "currency")))
    return ParsedFile(
        rows=rows,
        column_map={k: str(headers[i]).strip() for k, i in mapping.items()},
        ignored_columns=ignored,
        header_row=header_row_num,
    )


def to_rub(price: float, currency: str, rates: dict[str, float]) -> float:
    """Перевод в рубли по курсу из settings.yaml. KeyError, если валюты нет в настройках."""
    return round(price * rates[currency.upper()], 2)
