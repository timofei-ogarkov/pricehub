"""Сценарии целиком: обработать загрузку, записать решение по согласованию."""
from __future__ import annotations

import json
import logging

from app import ingest, match, report, validate
from app.db import log_event, utcnow

log = logging.getLogger("pricehub.service")

DECISIONS = ("approve", "reject")


class ServiceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def process_upload(conn, settings, supplier_id: str, filename: str, content: bytes,
                   source: str = "api", uploaded_by: str | None = None) -> dict:
    supplier = conn.execute("SELECT * FROM suppliers WHERE supplier_id = ?", (supplier_id,)).fetchone()
    if supplier is None:
        raise ServiceError(404, "UNKNOWN_SUPPLIER", f"Поставщик {supplier_id} не найден")
    if len(content) > settings.max_upload_mb * 1024 * 1024:
        raise ServiceError(413, "FILE_TOO_LARGE", f"Файл больше {settings.max_upload_mb:g} МБ")
    try:
        parsed = ingest.parse_file(filename, content, settings.column_aliases)
    except ingest.IngestError as exc:
        log_event(conn, "upload_failed", {"supplier_id": supplier_id, "filename": filename,
                                          "code": exc.code, "message": exc.message}, level="WARNING")
        raise ServiceError(422, exc.code, exc.message) from exc

    accepted, rejected = validate.validate_rows(parsed.rows, supplier["default_currency"], settings.currency_rates)
    matched, unmatched = match.match_rows(accepted, match.load_sku_map(conn, supplier_id))

    cur = conn.execute(
        "INSERT INTO uploads(supplier_id, filename, source, uploaded_by, uploaded_at, total_rows, "
        "accepted_count, rejected_count, unmatched_count, column_map, ignored_columns) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (supplier_id, filename, source, uploaded_by, utcnow(), len(parsed.rows), len(accepted), len(rejected),
         len(unmatched), json.dumps(parsed.column_map, ensure_ascii=False),
         json.dumps(parsed.ignored_columns, ensure_ascii=False)),
    )
    upload_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO price_rows(upload_id, row_num, supplier_sku, product_id, price, currency, price_rub) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(upload_id, r.row_num, r.supplier_sku, matched[r.row_num], r.price, r.currency, r.price_rub)
         for r in accepted],
    )
    conn.executemany(
        "INSERT INTO rejected_rows(upload_id, row_num, reason_code, raw_sku, raw_price) VALUES (?, ?, ?, ?, ?)",
        [(upload_id, r.row_num, r.reason_code, r.raw_sku, r.raw_price) for r in rejected],
    )
    changes_count = report.compute_changes(conn, upload_id, settings.approval_threshold_pct,
                                           settings.partial_threshold_pct)
    pending = conn.execute(
        "SELECT COUNT(*) FROM price_changes WHERE upload_id = ? AND status = 'pending'", (upload_id,)
    ).fetchone()[0]
    big_changes = conn.execute(
        "SELECT COUNT(*) FROM price_changes WHERE upload_id = ? AND ABS(change_pct) > ?",
        (upload_id, settings.report_threshold_pct),
    ).fetchone()[0]
    result = {
        "upload_id": upload_id,
        "supplier_id": supplier_id,
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "unmatched_count": len(unmatched),
        "changes_count": big_changes,
        "pending_approvals": pending,
        "ignored_columns": parsed.ignored_columns,
        "warning": conn.execute("SELECT warning FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone()[0],
    }
    log_event(conn, "upload_processed", {**result, "filename": filename, "source": source, "all_changes": changes_count})
    log.info("upload_processed %s", json.dumps(result, ensure_ascii=False))
    return result


def decide(conn, change_id: int, decision: str, decided_by: str, channel: str) -> dict:
    if decision not in DECISIONS:
        raise ServiceError(422, "BAD_DECISION", "decision должен быть approve или reject")
    change = conn.execute("SELECT * FROM price_changes WHERE change_id = ?", (change_id,)).fetchone()
    if change is None:
        raise ServiceError(404, "CHANGE_NOT_FOUND", f"Изменение {change_id} не найдено")
    if not change["requires_approval"]:
        raise ServiceError(409, "NOT_REQUIRED", "Это изменение не требует согласования")
    if change["status"] != "pending":
        prev = conn.execute("SELECT * FROM approvals WHERE change_id = ?", (change_id,)).fetchone()
        raise ServiceError(409, "ALREADY_DECIDED",
                           f"Уже решено: {prev['decision']} ({prev['decided_by']}, {prev['decided_at']})")
    decided_at = utcnow()
    conn.execute(
        "INSERT INTO approvals(change_id, decision, decided_by, decided_at, channel) VALUES (?, ?, ?, ?, ?)",
        (change_id, decision, decided_by, decided_at, channel),
    )
    status = "approved" if decision == "approve" else "rejected"
    conn.execute("UPDATE price_changes SET status = ? WHERE change_id = ?", (status, change_id))
    log_event(conn, "approval_decided", {"change_id": change_id, "decision": decision,
                                         "decided_by": decided_by, "channel": channel})
    return {"change_id": change_id, "decision": decision, "status": status,
            "decided_by": decided_by, "decided_at": decided_at, "channel": channel}


DEMO_FILES = [f"{sid}_week{w}.{'csv' if sid in ('S1', 'S3') else 'xlsx'}"
               for w in (1, 2) for sid in ("S1", "S2", "S3", "S4")]


def load_demo(conn, settings, prices_dir) -> int:
    """Загружает 8 демо-прайсов, если в базе ещё нет ни одной загрузки. Возвращает число загрузок."""
    if conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]:
        return 0
    for name in DEMO_FILES:
        process_upload(conn, settings, name.split("_")[0], name, (prices_dir / name).read_bytes(),
                       source="demo", uploaded_by="demo")
    return len(DEMO_FILES)


def pending_changes(conn, upload_id: int) -> list[dict]:
    return report.list_changes(conn, 0, upload_id=upload_id, status="pending")
