"""Работа с SQLite: схема, подключение, начальная загрузка каталога."""
from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id      TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    default_currency TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog (
    product_id TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    category   TEXT
);
CREATE TABLE IF NOT EXISTS supplier_sku_map (
    supplier_id  TEXT NOT NULL REFERENCES suppliers(supplier_id),
    supplier_sku TEXT NOT NULL,
    product_id   TEXT NOT NULL REFERENCES catalog(product_id),
    PRIMARY KEY (supplier_id, supplier_sku)
);
CREATE TABLE IF NOT EXISTS uploads (
    upload_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id     TEXT NOT NULL REFERENCES suppliers(supplier_id),
    filename        TEXT NOT NULL,
    source          TEXT NOT NULL,          -- web | telegram | api
    uploaded_by     TEXT,
    uploaded_at     TEXT NOT NULL,          -- UTC, ISO 8601
    total_rows      INTEGER NOT NULL,
    accepted_count  INTEGER NOT NULL,
    rejected_count  INTEGER NOT NULL,
    unmatched_count INTEGER NOT NULL,
    prev_upload_id  INTEGER REFERENCES uploads(upload_id),
    is_partial      INTEGER NOT NULL DEFAULT 0, -- 1 = неполный прайс, не база для сравнения
    warning         TEXT,
    column_map      TEXT,                   -- JSON: поле -> исходная колонка
    ignored_columns TEXT                    -- JSON: список колонок, которые не распознаны
);
CREATE TABLE IF NOT EXISTS price_rows (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id      INTEGER NOT NULL REFERENCES uploads(upload_id),
    row_num        INTEGER NOT NULL,
    supplier_sku   TEXT NOT NULL,
    product_id     TEXT REFERENCES catalog(product_id),   -- NULL = не сопоставлен
    price          REAL NOT NULL,
    currency       TEXT NOT NULL,
    price_rub      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_price_rows_upload ON price_rows(upload_id);
CREATE TABLE IF NOT EXISTS rejected_rows (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id   INTEGER NOT NULL REFERENCES uploads(upload_id),
    row_num     INTEGER NOT NULL,
    reason_code TEXT NOT NULL,
    raw_sku     TEXT,
    raw_price   TEXT
);
CREATE INDEX IF NOT EXISTS ix_rejected_upload ON rejected_rows(upload_id);
CREATE TABLE IF NOT EXISTS price_changes (
    change_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id         INTEGER NOT NULL REFERENCES uploads(upload_id),
    prev_upload_id    INTEGER NOT NULL REFERENCES uploads(upload_id),
    supplier_id       TEXT NOT NULL,
    product_id        TEXT NOT NULL,
    supplier_sku      TEXT NOT NULL,
    old_price_rub     REAL NOT NULL,
    new_price_rub     REAL NOT NULL,
    change_pct        REAL NOT NULL,
    requires_approval INTEGER NOT NULL,
    status            TEXT NOT NULL         -- info | pending | approved | rejected
);
CREATE INDEX IF NOT EXISTS ix_changes_upload ON price_changes(upload_id);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_id   INTEGER NOT NULL UNIQUE REFERENCES price_changes(change_id),
    decision    TEXT NOT NULL,              -- approve | reject
    decided_by  TEXT NOT NULL,
    decided_at  TEXT NOT NULL,              -- UTC, ISO 8601
    channel     TEXT NOT NULL               -- web | telegram | api
);
CREATE TABLE IF NOT EXISTS events_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    level   TEXT NOT NULL,
    event   TEXT NOT NULL,
    details TEXT
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(db_path: str):
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str, settings, root: Path) -> None:
    """Создаёт таблицы, поставщиков из настроек и (если пусто) каталог и соответствия из CSV."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        for sid, info in settings.suppliers.items():
            conn.execute(
                "INSERT INTO suppliers(supplier_id, name, default_currency) VALUES (?, ?, ?) "
                "ON CONFLICT(supplier_id) DO UPDATE SET name = excluded.name, "
                "default_currency = excluded.default_currency",
                (sid, info["name"], info["default_currency"].upper()),
            )
        if conn.execute("SELECT COUNT(*) FROM catalog").fetchone()[0] == 0 and settings.seed:
            with open(root / settings.seed["catalog"], encoding="utf-8") as f:
                conn.executemany(
                    "INSERT INTO catalog(product_id, name, category) VALUES (:product_id, :name, :category)",
                    list(csv.DictReader(f)),
                )
            with open(root / settings.seed["supplier_sku_map"], encoding="utf-8") as f:
                conn.executemany(
                    "INSERT INTO supplier_sku_map(supplier_id, supplier_sku, product_id) "
                    "VALUES (:supplier_id, :supplier_sku, :product_id)",
                    list(csv.DictReader(f)),
                )
            log_event(conn, "seed_loaded", {"catalog": settings.seed["catalog"]})


def _migrate(conn) -> None:
    """Добавляет колонки, которых нет в базе, созданной старой версией."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(uploads)")}
    for column, ddl in (("is_partial", "INTEGER NOT NULL DEFAULT 0"), ("warning", "TEXT")):
        if column not in have:
            conn.execute(f"ALTER TABLE uploads ADD COLUMN {column} {ddl}")


def log_event(conn, event: str, details: dict | None = None, level: str = "INFO") -> None:
    conn.execute(
        "INSERT INTO events_log(ts, level, event, details) VALUES (?, ?, ?, ?)",
        (utcnow(), level, event, json.dumps(details or {}, ensure_ascii=False)),
    )
