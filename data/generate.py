"""Генератор демо-данных PriceHub.

Создаёт каталог на 300 товаров, таблицу соответствий артикулов и по два прайса
(неделя 1 и неделя 2) на каждого из 4 поставщиков, в разных форматах.
В прайсы заложены дефекты в известном количестве (см. EXPECTED), тесты сверяют
с ними результат обработки.

Запуск: python data/generate.py [папка_вывода]
По умолчанию пишет в папку data/ рядом со скриптом.
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

from openpyxl import Workbook

SEED = 20261214
RATES = {"RUB": 1.0, "USD": 90.0, "EUR": 98.0}  # совпадает с config/settings.yaml

EXPECTED = {
    "rejected_total": 23,
    "rejected_by_reason": {
        "MISSING_SKU": 7,
        "PRICE_NOT_NUMBER": 6,
        "PRICE_NOT_POSITIVE": 4,
        "DUPLICATE_SKU": 6,
    },
    "unmatched_total": 11,
    "changes_above_5_pct": 17,
    "changes_above_15_pct": 6,
    "new_products_per_supplier": 5,
    "missing_products_per_supplier": 5,
}

SUPPLIERS = {
    # id: (префикс артикула, валюта, формат файла)
    "S1": ("TL", "RUB", "csv_semicolon_cp1251"),
    "S2": ("KG", "RUB", "xlsx_plain"),
    "S3": ("MP", "EUR", "csv_comma_utf8"),
    "S4": ("AB", "USD", "xlsx_title_row"),
}

# Сколько дефектов в каком файле: (поставщик, неделя) -> {код: число}
DEFECTS = {
    ("S1", 1): {"MISSING_SKU": 2, "PRICE_NOT_POSITIVE": 1, "UNMATCHED": 3},
    ("S1", 2): {"PRICE_NOT_NUMBER": 2, "DUPLICATE_SKU": 1},
    ("S2", 1): {"PRICE_NOT_NUMBER": 1, "DUPLICATE_SKU": 2},
    ("S2", 2): {"MISSING_SKU": 2, "PRICE_NOT_POSITIVE": 1, "UNMATCHED": 3},
    ("S3", 1): {"MISSING_SKU": 1, "PRICE_NOT_POSITIVE": 1, "UNMATCHED": 2},
    ("S3", 2): {"PRICE_NOT_NUMBER": 2, "DUPLICATE_SKU": 1},
    ("S4", 1): {"PRICE_NOT_NUMBER": 1, "DUPLICATE_SKU": 1},
    ("S4", 2): {"MISSING_SKU": 2, "PRICE_NOT_POSITIVE": 1, "DUPLICATE_SKU": 1, "UNMATCHED": 3},
}

# Крупные изменения цены во второй неделе: поставщик -> (рост >15%, рост 5-15%, падение 5-15%)
BIG_CHANGES = {
    "S1": (2, 2, 1),
    "S2": (1, 2, 1),
    "S3": (2, 2, 0),
    "S4": (1, 2, 1),
}

CATEGORIES = {
    "Сумки": (["Сумка-тоут", "Сумка через плечо", "Клатч", "Сумка-шоппер", "Саквояж"], 2500, 18000),
    "Рюкзаки": (["Рюкзак городской", "Рюкзак-трансформер", "Мини-рюкзак"], 2000, 12000),
    "Кошельки": (["Кошелёк", "Портмоне", "Картхолдер"], 800, 6000),
    "Ремни": (["Ремень классический", "Ремень джинсовый"], 900, 5000),
    "Чемоданы": (["Чемодан ручная кладь", "Чемодан средний", "Дорожная сумка"], 4000, 25000),
    "Аксессуары": (["Обложка для паспорта", "Ключница", "Косметичка"], 600, 3500),
}
MATERIALS = ["кожа", "экокожа", "замша", "текстиль", "нейлон"]
COLORS = ["чёрный", "коричневый", "бежевый", "бордовый", "серый", "синий", "оливковый"]

BAD_PRICE_TEXTS = ["по запросу", "—", "уточняйте", "n/a"]
BAD_PRICE_VALUES = [0, -150, 0, -5]


def build_catalog(rng: random.Random) -> list[dict]:
    products = []
    cats = list(CATEGORIES)
    for i in range(1, 301):
        cat = cats[(i - 1) % len(cats)]
        kinds, lo, hi = CATEGORIES[cat]
        name = f"{rng.choice(kinds)}, {rng.choice(MATERIALS)}, {rng.choice(COLORS)}"
        products.append({
            "product_id": f"VR-{i:04d}",
            "name": name,
            "category": cat,
            "base_price": round(rng.uniform(lo, hi), -1),
        })
    return products


def pct_factor(rng: random.Random, kind: str) -> float:
    if kind == "up_big":
        return 1 + rng.uniform(0.17, 0.35)
    if kind == "up_mid":
        return 1 + rng.uniform(0.065, 0.135)
    if kind == "down_mid":
        return 1 - rng.uniform(0.065, 0.12)
    # фон: 60% без изменений, остальное шум в пределах 2.5%
    return 1.0 if rng.random() < 0.6 else 1 + rng.uniform(-0.025, 0.025)


def money(value: float, currency: str) -> float:
    return round(value, 2)


def main(out_dir: Path) -> dict:
    rng = random.Random(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prices").mkdir(exist_ok=True)

    catalog = build_catalog(rng)
    by_id = {p["product_id"]: p for p in catalog}

    map_rows = []
    price_files = {}
    unmatched_counter = 900
    for sid, (prefix, currency, fmt) in SUPPLIERS.items():
        products = rng.sample([p["product_id"] for p in catalog], 120)
        skus = {pid: f"{prefix}-{1000 + n * 7}" for n, pid in enumerate(products)}
        for pid in products:
            map_rows.append({"supplier_id": sid, "supplier_sku": skus[pid], "product_id": pid})

        week1_ids = products[:110]
        dropped = set(products[:5])            # пропадут во второй неделе
        added = products[110:115]              # появятся во второй неделе
        reserve = products[115:120]            # в прайсах только как битые строки
        week2_ids = [p for p in week1_ids if p not in dropped] + added

        factor = {pid: rng.uniform(0.85, 1.15) for pid in products}
        price1 = {pid: money(by_id[pid]["base_price"] * factor[pid] / RATES[currency], currency)
                  for pid in products}

        common = [p for p in week1_ids if p not in dropped]
        n_up_big, n_up_mid, n_down_mid = BIG_CHANGES[sid]
        chosen = rng.sample(common, n_up_big + n_up_mid + n_down_mid)
        kinds = {}
        for pid in chosen[:n_up_big]:
            kinds[pid] = "up_big"
        for pid in chosen[n_up_big:n_up_big + n_up_mid]:
            kinds[pid] = "up_mid"
        for pid in chosen[n_up_big + n_up_mid:]:
            kinds[pid] = "down_mid"
        price2 = dict(price1)
        for pid in common:
            price2[pid] = money(price1[pid] * pct_factor(rng, kinds.get(pid, "noise")), currency)

        for week, ids, prices in ((1, week1_ids, price1), (2, week2_ids, price2)):
            rows = [[skus[pid], by_id[pid]["name"], prices[pid], currency] for pid in ids]
            defects = DEFECTS.get((sid, week), {})
            extra = []
            for _ in range(defects.get("MISSING_SKU", 0)):
                pid = rng.choice(ids)
                extra.append(["", by_id[pid]["name"], prices[pid], currency])
            for k in range(defects.get("PRICE_NOT_NUMBER", 0)):
                pid = reserve[k]
                extra.append([skus[pid], by_id[pid]["name"], BAD_PRICE_TEXTS[(k + week) % 4], currency])
            for k in range(defects.get("PRICE_NOT_POSITIVE", 0)):
                pid = reserve[2 + k]
                extra.append([skus[pid], by_id[pid]["name"], BAD_PRICE_VALUES[(k + week) % 4], currency])
            for k in range(defects.get("UNMATCHED", 0)):
                unmatched_counter += 1
                extra.append([f"{prefix}-{unmatched_counter}", "Новинка без привязки", round(rng.uniform(10, 200), 2) if currency != "RUB" else round(rng.uniform(900, 9000), 2), currency])
            # дубли вставляем после оригинала: первая строка принимается, вторая отклоняется
            dup_sources = rng.sample(rows, defects.get("DUPLICATE_SKU", 0))
            for src in extra:
                rows.insert(rng.randrange(len(rows) + 1), src)
            for src in dup_sources:
                pos = rows.index(src)
                rows.insert(rng.randrange(pos + 1, len(rows) + 1), [src[0], src[1], src[2], currency])
            price_files[(sid, week)] = rows

    # каталог и таблица соответствий
    with open(out_dir / "catalog.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["product_id", "name", "category"])
        for p in catalog:
            w.writerow([p["product_id"], p["name"], p["category"]])
    with open(out_dir / "supplier_sku_map.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["supplier_id", "supplier_sku", "product_id"])
        w.writeheader()
        w.writerows(map_rows)

    for (sid, week), rows in price_files.items():
        fmt = SUPPLIERS[sid][2]
        write_price_file(out_dir / "prices", sid, week, fmt, rows)

    (out_dir / "expected.json").write_text(json.dumps(EXPECTED, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return EXPECTED


def fmt_ru(value) -> str:
    """1234.5 -> '1 234,50' (как в выгрузке из 1С)."""
    if isinstance(value, str):
        return value
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{sign}{' '.join(groups)},{frac}"


def write_price_file(folder: Path, sid: str, week: int, fmt: str, rows: list[list]) -> None:
    name = f"{sid}_week{week}"
    if fmt == "csv_semicolon_cp1251":
        with open(folder / f"{name}.csv", "w", newline="", encoding="cp1251") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Артикул", "Наименование", "Цена, руб"])
            for sku, title, price, _ in rows:
                w.writerow([sku, title, fmt_ru(price)])
    elif fmt == "csv_comma_utf8":
        with open(folder / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["SKU", "Description", "Price", "Currency"])
            for sku, title, price, cur in rows:
                w.writerow([sku, title, price, cur])
    elif fmt == "xlsx_plain":
        wb = Workbook()
        ws = wb.active
        ws.title = "Прайс"
        ws.append(["Код товара", "Наименование", "Цена опт.", "Остаток"])
        for i, (sku, title, price, _) in enumerate(rows):
            ws.append([sku, title, price, 5 + (i * 13) % 40])
        save_xlsx(wb, folder / f"{name}.xlsx")
    elif fmt == "xlsx_title_row":
        wb = Workbook()
        ws = wb.active
        ws.title = "Price list"
        ws.append([f"Asia Bags Trading price list, week {week}"])
        ws.append([])
        ws.append(["Item code", "Item name", "Price USD", "MOQ"])
        for sku, title, price, _ in rows:
            ws.append([sku, title, price, 10])
        save_xlsx(wb, folder / f"{name}.xlsx")
    else:
        raise ValueError(fmt)


def save_xlsx(wb: Workbook, path: Path) -> None:
    # фиксируем дату создания, чтобы файл был одинаковым при каждом запуске
    import datetime as dt
    fixed = dt.datetime(2026, 12, 1, 9, 0, 0)
    wb.properties.created = fixed
    wb.properties.modified = fixed
    wb.save(path)


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    main(target)
    print(f"Данные записаны в {target}")
