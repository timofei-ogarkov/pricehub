import pytest

from app.config import load_settings
from app.ingest import IngestError, map_columns, build_alias_index, parse_file, to_rub
from tests.conftest import PRICES

ALIASES = load_settings().column_aliases


def test_normalizes_column_aliases():
    index = build_alias_index(ALIASES)
    headers = ["  Код товара ", "Наименование", "ЦЕНА ОПТ.", "Валюта:", "Остаток"]
    mapping, ignored = map_columns(headers, index)
    assert mapping == {"supplier_sku": 0, "price": 2, "currency": 3}
    assert ignored == ["Наименование", "Остаток"]
    for header in ("Артикул", "SKU", "sku", "Item code", "Артикул поставщика"):
        assert index[header.lower()] == "supplier_sku"


def test_unknown_column_is_ignored_but_missing_price_column_fails():
    content = "Артикул;Стоимость\nA-1;100\n".encode()
    with pytest.raises(IngestError) as err:
        parse_file("x.csv", content, ALIASES)
    assert err.value.code == "MISSING_COLUMN"


def test_two_columns_for_one_field_are_refused():
    content = "SKU,Цена,Price\nA-1,100,110\n".encode()
    with pytest.raises(IngestError) as err:
        parse_file("x.csv", content, ALIASES)
    assert err.value.code == "AMBIGUOUS_COLUMN"


def test_converts_currency_by_settings_rate():
    rates = load_settings().currency_rates
    assert to_rub(10, "EUR", rates) == round(10 * rates["EUR"], 2)
    assert to_rub(12.34, "usd", rates) == round(12.34 * rates["USD"], 2)
    assert to_rub(500, "RUB", rates) == 500


def test_reads_cp1251_semicolon_csv_with_commas_in_names():
    parsed = parse_file("S1_week1.csv", (PRICES / "S1_week1.csv").read_bytes(), ALIASES)
    assert parsed.column_map == {"supplier_sku": "Артикул", "price": "Цена, руб"}
    first = parsed.rows[0]
    assert first.row_num == 2
    assert first.supplier_sku.startswith("TL-")


def test_finds_header_below_title_row_in_xlsx():
    parsed = parse_file("S4_week1.xlsx", (PRICES / "S4_week1.xlsx").read_bytes(), ALIASES)
    assert parsed.header_row == 3
    assert parsed.rows[0].row_num == 4
    assert "MOQ" in parsed.ignored_columns


def test_unsupported_format():
    with pytest.raises(IngestError) as err:
        parse_file("price.pdf", b"%PDF", ALIASES)
    assert err.value.code == "UNSUPPORTED_FORMAT"
