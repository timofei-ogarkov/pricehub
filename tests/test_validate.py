from app.ingest import RawRow
from app.validate import (DUPLICATE_SKU, MISSING_SKU, PRICE_NOT_NUMBER, PRICE_NOT_POSITIVE, normalize_sku,
                          parse_price, validate_rows)

RATES = {"RUB": 1.0, "USD": 90.0, "EUR": 98.0}


def run(rows, currency="RUB"):
    return validate_rows(rows, currency, RATES)


def test_rejects_row_without_sku_with_reason():
    accepted, rejected = run([RawRow(2, "", 100), RawRow(3, "   ", 200), RawRow(4, None, 300), RawRow(5, "A-1", 400)])
    assert [r.row_num for r in rejected] == [2, 3, 4]
    assert {r.reason_code for r in rejected} == {MISSING_SKU}
    assert [a.supplier_sku for a in accepted] == ["A-1"]


def test_rejects_non_numeric_price():
    accepted, rejected = run([RawRow(2, "A-1", "по запросу"), RawRow(3, "A-2", "—"), RawRow(4, "A-3", "12,5,0"),
                              RawRow(5, "A-4", "1 234,50")])
    assert [(r.row_num, r.reason_code) for r in rejected] == [(2, PRICE_NOT_NUMBER), (3, PRICE_NOT_NUMBER),
                                                              (4, PRICE_NOT_NUMBER)]
    assert accepted[0].price == 1234.5


def test_rejects_zero_and_negative_price():
    _, rejected = run([RawRow(2, "A-1", 0), RawRow(3, "A-2", "-150"), RawRow(4, "A-3", -0.01)])
    assert [r.reason_code for r in rejected] == [PRICE_NOT_POSITIVE] * 3


def test_rejects_duplicate_sku_in_same_file():
    accepted, rejected = run([RawRow(2, "A-1", 100), RawRow(3, "a-1 ", 120), RawRow(4, "A-2", 50)])
    assert [(r.row_num, r.reason_code) for r in rejected] == [(3, DUPLICATE_SKU)]
    assert accepted[0].price == 100  # первая строка выигрывает


def test_price_formats():
    assert parse_price("1 234,50") == 1234.5
    assert parse_price("1,234.50") == 1234.5
    assert parse_price("1.234,50") == 1234.5
    assert parse_price("99") == 99
    assert parse_price(12.3) == 12.3
    assert parse_price("") is None
    assert parse_price(float("nan")) is None


def test_numeric_sku_from_excel_keeps_no_fraction():
    assert normalize_sku(12345.0) == "12345"
    assert normalize_sku(" ab-1 ") == "AB-1"


def test_currency_column_overrides_supplier_default():
    accepted, _ = run([RawRow(2, "A-1", 10, "EUR"), RawRow(3, "A-2", 10, None), RawRow(4, "A-3", 10, "$")], "USD")
    assert [(a.currency, a.price_rub) for a in accepted] == [("EUR", 980.0), ("USD", 900.0), ("USD", 900.0)]
