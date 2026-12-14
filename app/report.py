"""Изменения цены относительно прошлого прайса поставщика, отчёт по загрузке, лучший поставщик."""
from __future__ import annotations

import json
from collections import Counter

from app.validate import REASON_TEXT


def previous_upload_id(conn, supplier_id: str, upload_id: int) -> int | None:
    row = conn.execute(
        "SELECT MAX(upload_id) FROM uploads WHERE supplier_id = ? AND upload_id < ? AND is_partial = 0",
        (supplier_id, upload_id),
    ).fetchone()
    return row[0]


def _prices_by_product(conn, upload_id: int) -> dict[str, tuple[float, str]]:
    rows = conn.execute(
        "SELECT product_id, price_rub, supplier_sku FROM price_rows "
        "WHERE upload_id = ? AND product_id IS NOT NULL",
        (upload_id,),
    ).fetchall()
    return {r["product_id"]: (r["price_rub"], r["supplier_sku"]) for r in rows}


def compute_changes(conn, upload_id: int, approval_threshold_pct: float, partial_threshold_pct: float = 50) -> int:
    """Пишет в price_changes все ненулевые изменения цены. Возвращает их число.

    Сравнение идёт с последним полным прайсом поставщика. Если в новом прайсе меньше
    partial_threshold_pct % товаров из него, загрузка помечается неполной.
    """
    upload = conn.execute("SELECT supplier_id FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone()
    prev_id = previous_upload_id(conn, upload["supplier_id"], upload_id)
    conn.execute("UPDATE uploads SET prev_upload_id = ? WHERE upload_id = ?", (prev_id, upload_id))
    if prev_id is None:
        return 0
    old = _prices_by_product(conn, prev_id)
    new = _prices_by_product(conn, upload_id)
    covered = len(set(new) & set(old))
    if old and covered * 100 < len(old) * partial_threshold_pct:
        warning = (f"Похоже на неполный прайс: в нём {covered} из {len(old)} товаров прошлого прайса "
                   f"(загрузка #{prev_id}). Изменения цен посчитаны, но базой для следующего сравнения "
                   f"и для выбора лучшего поставщика остаётся загрузка #{prev_id}.")
        conn.execute("UPDATE uploads SET is_partial = 1, warning = ? WHERE upload_id = ?", (warning, upload_id))
    count = 0
    for product_id, (new_price, sku) in sorted(new.items()):
        if product_id not in old:
            continue
        old_price = old[product_id][0]
        if old_price == new_price:
            continue
        pct = round((new_price - old_price) / old_price * 100, 2)
        needs_approval = pct > approval_threshold_pct
        conn.execute(
            "INSERT INTO price_changes(upload_id, prev_upload_id, supplier_id, product_id, supplier_sku, "
            "old_price_rub, new_price_rub, change_pct, requires_approval, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (upload_id, prev_id, upload["supplier_id"], product_id, sku, old_price, new_price, pct,
             int(needs_approval), "pending" if needs_approval else "info"),
        )
        count += 1
    return count


def list_changes(conn, min_pct: float = 0, upload_id: int | None = None, status: str | None = None) -> list[dict]:
    """Изменения, где |изменение| строго больше min_pct."""
    sql = (
        "SELECT pc.*, c.name AS product_name, s.name AS supplier_name, "
        "a.decision, a.decided_by, a.decided_at, a.channel "
        "FROM price_changes pc "
        "JOIN catalog c ON c.product_id = pc.product_id "
        "JOIN suppliers s ON s.supplier_id = pc.supplier_id "
        "LEFT JOIN approvals a ON a.change_id = pc.change_id "
        "WHERE ABS(pc.change_pct) > ?"
    )
    params: list = [min_pct]
    if upload_id is not None:
        sql += " AND pc.upload_id = ?"
        params.append(upload_id)
    if status:
        sql += " AND pc.status = ?"
        params.append(status)
    sql += " ORDER BY ABS(pc.change_pct) DESC, pc.change_id"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def best_suppliers(conn, product_ids: list[str] | None = None) -> list[dict]:
    """Самая низкая цена в рублях по каждому товару среди последних прайсов всех поставщиков.

    Предложение не учитывается, если по нему отклонили рост цены.
    """
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT supplier_id, MAX(upload_id) AS upload_id FROM uploads WHERE is_partial = 0 GROUP BY supplier_id
        )
        SELECT pr.product_id, c.name AS product_name, u.supplier_id, s.name AS supplier_name,
               pr.price_rub, pr.upload_id
        FROM price_rows pr
        JOIN latest u ON u.upload_id = pr.upload_id
        JOIN suppliers s ON s.supplier_id = u.supplier_id
        JOIN catalog c ON c.product_id = pr.product_id
        WHERE pr.product_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM price_changes pc
              WHERE pc.upload_id = pr.upload_id AND pc.product_id = pr.product_id AND pc.status = 'rejected'
          )
        ORDER BY pr.product_id, pr.price_rub, u.supplier_id
        """
    ).fetchall()
    wanted = set(product_ids) if product_ids is not None else None
    best: dict[str, dict] = {}
    offers: Counter = Counter()
    for r in rows:
        pid = r["product_id"]
        if wanted is not None and pid not in wanted:
            continue
        offers[pid] += 1
        if pid not in best:  # строки уже отсортированы по цене
            best[pid] = {
                "product_id": pid,
                "product_name": r["product_name"],
                "best_supplier_id": r["supplier_id"],
                "best_supplier_name": r["supplier_name"],
                "best_price_rub": r["price_rub"],
            }
    for pid, item in best.items():
        item["offers"] = offers[pid]
    return [best[pid] for pid in sorted(best)]


def build_report(conn, upload_id: int, threshold_pct: float) -> dict | None:
    upload = conn.execute(
        "SELECT u.*, s.name AS supplier_name FROM uploads u JOIN suppliers s USING (supplier_id) "
        "WHERE upload_id = ?",
        (upload_id,),
    ).fetchone()
    if upload is None:
        return None
    rejected = conn.execute(
        "SELECT reason_code, COUNT(*) AS n FROM rejected_rows WHERE upload_id = ? GROUP BY reason_code",
        (upload_id,),
    ).fetchall()
    unmatched = conn.execute(
        "SELECT row_num, supplier_sku, price, currency, price_rub FROM price_rows "
        "WHERE upload_id = ? AND product_id IS NULL ORDER BY row_num",
        (upload_id,),
    ).fetchall()

    new_products, missing_products = [], []
    prev_id = upload["prev_upload_id"]
    if prev_id is not None:
        cur = _prices_by_product(conn, upload_id)
        old = _prices_by_product(conn, prev_id)
        names = {r["product_id"]: r["name"] for r in conn.execute("SELECT product_id, name FROM catalog")}
        new_products = [{"product_id": p, "product_name": names[p], "supplier_sku": cur[p][1], "price_rub": cur[p][0]}
                        for p in sorted(set(cur) - set(old))]
        if not upload["is_partial"]:  # у неполного прайса "пропавшие" товары ничего не значат
            missing_products = [{"product_id": p, "product_name": names[p], "supplier_sku": old[p][1],
                                 "last_price_rub": old[p][0]} for p in sorted(set(old) - set(cur))]

    changes = list_changes(conn, threshold_pct, upload_id=upload_id)
    product_ids = [r["product_id"] for r in conn.execute(
        "SELECT product_id FROM price_rows WHERE upload_id = ? AND product_id IS NOT NULL", (upload_id,))]

    return {
        "upload_id": upload_id,
        "supplier_id": upload["supplier_id"],
        "supplier_name": upload["supplier_name"],
        "filename": upload["filename"],
        "source": upload["source"],
        "uploaded_at": upload["uploaded_at"],
        "prev_upload_id": prev_id,
        "is_partial": bool(upload["is_partial"]),
        "warning": upload["warning"],
        "total_rows": upload["total_rows"],
        "accepted_count": upload["accepted_count"],
        "rejected_count": upload["rejected_count"],
        "rejected_by_reason": {r["reason_code"]: r["n"] for r in rejected},
        "reason_text": REASON_TEXT,
        "column_map": json.loads(upload["column_map"] or "{}"),
        "ignored_columns": json.loads(upload["ignored_columns"] or "[]"),
        "unmatched_count": upload["unmatched_count"],
        "unmatched": [dict(r) for r in unmatched],
        "threshold_pct": threshold_pct,
        "changes": changes,
        "pending_approvals": sum(1 for c in changes if c["status"] == "pending"),
        "new_products": new_products,
        "missing_products": missing_products,
        "best_suppliers": best_suppliers(conn, product_ids),
    }
