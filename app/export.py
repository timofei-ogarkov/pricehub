"""Экспорт загрузки в XLSX: листы Принято, Отклонено, Изменения."""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Font

from app.validate import REASON_TEXT

SHEETS = ("Принято", "Отклонено", "Изменения")


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list], first: bool = False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append(row)
    ws.freeze_panes = "A2"
    for col, name in zip(ws.columns, header):
        width = max([len(str(name))] + [len(str(c.value)) for c in col if c.value is not None])
        ws.column_dimensions[col[0].column_letter].width = min(width + 2, 60)
    return ws


def build_xlsx(conn, upload_id: int, threshold_pct: float) -> bytes:
    accepted = conn.execute(
        "SELECT pr.row_num, pr.supplier_sku, pr.product_id, c.name, pr.price, pr.currency, pr.price_rub "
        "FROM price_rows pr LEFT JOIN catalog c ON c.product_id = pr.product_id "
        "WHERE pr.upload_id = ? ORDER BY pr.row_num",
        (upload_id,),
    ).fetchall()
    rejected = conn.execute(
        "SELECT row_num, reason_code, raw_sku, raw_price FROM rejected_rows WHERE upload_id = ? ORDER BY row_num",
        (upload_id,),
    ).fetchall()
    changes = conn.execute(
        "SELECT pc.supplier_sku, pc.product_id, c.name, pc.old_price_rub, pc.new_price_rub, pc.change_pct, "
        "pc.status, a.decided_by, a.decided_at "
        "FROM price_changes pc JOIN catalog c ON c.product_id = pc.product_id "
        "LEFT JOIN approvals a ON a.change_id = pc.change_id "
        "WHERE pc.upload_id = ? AND ABS(pc.change_pct) > ? ORDER BY ABS(pc.change_pct) DESC",
        (upload_id, threshold_pct),
    ).fetchall()

    wb = Workbook()
    _sheet(wb, SHEETS[0], ["Строка", "Артикул поставщика", "Товар", "Название", "Цена", "Валюта", "Цена, ₽"],
           [[r[0], r[1], r[2] or "не сопоставлен", r[3] or "", r[4], r[5], r[6]] for r in accepted], first=True)
    _sheet(wb, SHEETS[1], ["Строка", "Код причины", "Причина", "Артикул", "Цена в файле"],
           [[r[0], r[1], REASON_TEXT.get(r[1], r[1]), r[2], r[3]] for r in rejected])
    _sheet(wb, SHEETS[2], ["Артикул поставщика", "Товар", "Название", "Было, ₽", "Стало, ₽", "Изменение, %",
                           "Статус", "Кто решил", "Когда (UTC)"],
           [list(r) for r in changes])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
