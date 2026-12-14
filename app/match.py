"""Сопоставление артикулов поставщика с каталогом через supplier_sku_map."""
from __future__ import annotations

from app.validate import AcceptedRow


def load_sku_map(conn, supplier_id: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT supplier_sku, product_id FROM supplier_sku_map WHERE supplier_id = ?", (supplier_id,)
    ).fetchall()
    return {r["supplier_sku"].strip().upper(): r["product_id"] for r in rows}


def match_rows(rows: list[AcceptedRow], sku_map: dict[str, str]) -> tuple[dict[int, str | None], list[AcceptedRow]]:
    """Возвращает (номер строки -> product_id или None, несопоставленные строки)."""
    matched: dict[int, str | None] = {}
    unmatched: list[AcceptedRow] = []
    for row in rows:
        product_id = sku_map.get(row.supplier_sku)
        matched[row.row_num] = product_id
        if product_id is None:
            unmatched.append(row)
    return matched, unmatched
