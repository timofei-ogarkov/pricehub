"""Проверка строк прайса. Каждая отклонённая строка получает код причины."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.ingest import RawRow, to_rub

MISSING_SKU = "MISSING_SKU"
PRICE_NOT_NUMBER = "PRICE_NOT_NUMBER"
PRICE_NOT_POSITIVE = "PRICE_NOT_POSITIVE"
DUPLICATE_SKU = "DUPLICATE_SKU"
UNKNOWN_CURRENCY = "UNKNOWN_CURRENCY"

REASON_TEXT = {
    MISSING_SKU: "Нет артикула",
    PRICE_NOT_NUMBER: "Цена не число",
    PRICE_NOT_POSITIVE: "Цена ноль или меньше",
    DUPLICATE_SKU: "Артикул повторяется в файле",
    UNKNOWN_CURRENCY: "Валюты нет в настройках",
}

_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_CURRENCY_SIGNS = {"₽": "RUB", "РУБ": "RUB", "Р": "RUB", "RUR": "RUB", "$": "USD", "€": "EUR"}


@dataclass
class AcceptedRow:
    row_num: int
    supplier_sku: str
    price: float
    currency: str
    price_rub: float


@dataclass
class RejectedRow:
    row_num: int
    reason_code: str
    raw_sku: str
    raw_price: str


def normalize_sku(value) -> str:
    """Артикул как строка. Число из Excel 12345.0 становится '12345'."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).replace(" ", " ").strip().upper()


def parse_price(value) -> float | None:
    """'1 234,50' -> 1234.5; '1,234.50' -> 1234.5; текст -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if isinstance(value, float) and (math.isnan(value) or math.isinf(value)) else float(value)
    text = str(value)
    for ch in (" ", " ", " ", "₽"):
        text = text.replace(ch, "")
    if "," in text and "." in text:
        # последний разделитель считаем десятичным
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    else:
        text = text.replace(",", ".")
    return float(text) if _NUMBER.match(text) else None


def normalize_currency(value, default: str) -> str:
    text = "" if value is None else str(value).strip().upper()
    if not text:
        return default.upper()
    return _CURRENCY_SIGNS.get(text, text)


def validate_rows(rows: list[RawRow], default_currency: str, rates: dict[str, float]):
    """Возвращает (принятые, отклонённые). Из повторов артикула принимается первая корректная строка."""
    accepted: list[AcceptedRow] = []
    rejected: list[RejectedRow] = []
    seen: set[str] = set()
    for row in rows:
        sku = normalize_sku(row.supplier_sku)
        raw_price = "" if row.price is None else str(row.price)

        def reject(code: str) -> None:
            rejected.append(RejectedRow(row.row_num, code, sku, raw_price))

        if not sku:
            reject(MISSING_SKU)
            continue
        price = parse_price(row.price)
        if price is None:
            reject(PRICE_NOT_NUMBER)
            continue
        if price <= 0:
            reject(PRICE_NOT_POSITIVE)
            continue
        currency = normalize_currency(row.currency, default_currency)
        if currency not in rates:
            reject(UNKNOWN_CURRENCY)
            continue
        if sku in seen:
            reject(DUPLICATE_SKU)
            continue
        seen.add(sku)
        accepted.append(AcceptedRow(row.row_num, sku, round(price, 2), currency, to_rub(price, currency, rates)))
    return accepted, rejected
