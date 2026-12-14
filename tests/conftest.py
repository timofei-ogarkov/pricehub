import json
import os
import tempfile
from pathlib import Path

# Логи тестов пишем во временную папку, а не в var/ рабочего сервера (BUG-001)
os.environ["PRICEHUB_LOG_DIR"] = tempfile.mkdtemp(prefix="pricehub-test-logs-")

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT, load_settings
from app.db import connect, init_db
from app.main import create_app

DATA = ROOT / "data"
PRICES = DATA / "prices"
EXPECTED = json.loads((DATA / "expected.json").read_text(encoding="utf-8"))
TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
FILES = [f"{sid}_week{w}.{'csv' if sid in ('S1', 'S3') else 'xlsx'}"
         for w in (1, 2) for sid in ("S1", "S2", "S3", "S4")]


class FakeNotifier:
    status = "fake"

    def __init__(self):
        self.calls = []

    async def upload_processed(self, upload_id, chat_id=None):
        self.calls.append(upload_id)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_NOTIFY_CHAT_ID"):
        monkeypatch.setenv(var, "")
    s = load_settings()
    s.token = TOKEN
    s.db_path = str(tmp_path / "test.db")
    s.telegram_token = ""
    return s


@pytest.fixture
def conn(settings):
    init_db(settings.db_path, settings, ROOT)
    with connect(settings.db_path) as c:
        yield c


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def client(settings, notifier):
    app = create_app(settings, notifier=notifier, start_bot=False)
    with TestClient(app) as c:
        yield c


def upload(client, filename, supplier_id=None):
    path = PRICES / filename
    supplier_id = supplier_id or filename.split("_")[0]
    resp = client.post("/uploads", data={"supplier_id": supplier_id},
                       files={"file": (path.name, path.read_bytes())}, headers=AUTH)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture
def loaded(client):
    """Загружены все 8 прайсов: сначала неделя 1, потом неделя 2."""
    return [upload(client, f) for f in FILES]
