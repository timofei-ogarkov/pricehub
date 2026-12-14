"""Настройки: config/settings.yaml, config/column_aliases.yaml и переменные окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    currency_rates: dict[str, float]
    report_threshold_pct: float
    approval_threshold_pct: float
    max_upload_mb: float
    partial_threshold_pct: float
    timezone: str
    suppliers: dict[str, dict]
    seed: dict[str, str]
    column_aliases: dict[str, list[str]]
    token: str = ""
    db_path: str = "var/pricehub.db"
    log_dir: str = "var"
    load_demo: bool = False
    public_base_url: str = "http://localhost:8000"
    telegram_token: str = ""
    telegram_allowed_chat_ids: set[int] = field(default_factory=set)
    telegram_notify_chat_id: int | None = None


def _read_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_dotenv(path: Path) -> None:
    """Минимальный разбор .env: KEY=VALUE, без перезаписи уже заданных переменных."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _int_set(raw: str) -> set[int]:
    return {int(x) for x in raw.replace(" ", "").split(",") if x}


def load_settings(settings_path: Path | None = None, aliases_path: Path | None = None) -> Settings:
    load_dotenv(ROOT / ".env")
    raw = _read_yaml(settings_path or ROOT / "config" / "settings.yaml")
    aliases = _read_yaml(aliases_path or ROOT / "config" / "column_aliases.yaml")
    notify = os.environ.get("TELEGRAM_NOTIFY_CHAT_ID", "").strip()
    return Settings(
        currency_rates={k.upper(): float(v) for k, v in raw["currency_rates"].items()},
        report_threshold_pct=float(raw.get("report_threshold_pct", 5)),
        approval_threshold_pct=float(raw.get("approval_threshold_pct", 15)),
        max_upload_mb=float(raw.get("max_upload_mb", 5)),
        partial_threshold_pct=float(raw.get("partial_threshold_pct", 50)),
        timezone=raw.get("timezone", "UTC"),
        suppliers=raw["suppliers"],
        seed=raw.get("seed", {}),
        column_aliases=aliases,
        token=os.environ.get("PRICEHUB_TOKEN", ""),
        db_path=os.environ.get("PRICEHUB_DB", "var/pricehub.db"),
        log_dir=os.environ.get("PRICEHUB_LOG_DIR", "var"),
        load_demo=os.environ.get("PRICEHUB_LOAD_DEMO", "") in ("1", "true", "yes"),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_allowed_chat_ids=_int_set(os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "")),
        telegram_notify_chat_id=int(notify) if notify else None,
    )
