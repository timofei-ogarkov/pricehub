from datetime import datetime, timedelta, timezone
from io import BytesIO

from openpyxl import load_workbook

from tests.conftest import AUTH, upload


def csv_bytes(text: str) -> bytes:
    return text.encode("utf-8")


def post_csv(client, supplier_id, text, name="p.csv"):
    resp = client.post("/uploads", data={"supplier_id": supplier_id}, files={"file": (name, csv_bytes(text))},
                       headers=AUTH)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_health_endpoint_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok" and body["db"] == "ok"


def test_upload_endpoint_returns_counts(client):
    body = upload(client, "S1_week1.csv")
    assert body["upload_id"] == 1
    assert body["accepted_count"] == 113
    assert body["rejected_count"] == 3
    assert body["unmatched_count"] == 3


def test_upload_requires_token(client):
    resp = client.post("/uploads", data={"supplier_id": "S1"}, files={"file": ("a.csv", b"SKU,Price\nA,1\n")})
    assert resp.status_code == 401


def test_upload_with_unknown_columns_returns_422(client):
    resp = client.post("/uploads", data={"supplier_id": "S1"}, files={"file": ("a.csv", b"foo,bar\n1,2\n")},
                       headers=AUTH)
    assert resp.status_code == 422
    assert resp.json()["code"] == "MISSING_COLUMN"


def test_approval_decision_is_logged_with_time(loaded, client):
    change = client.get("/changes?min_pct=0&status=pending", headers=AUTH).json()[0]
    before = datetime.now(timezone.utc) - timedelta(seconds=5)
    resp = client.post(f"/approvals/{change['change_id']}", json={"decision": "approve"}, headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "approve" and body["decided_by"] == "api:owner"
    decided_at = datetime.fromisoformat(body["decided_at"])
    assert before <= decided_at <= datetime.now(timezone.utc) + timedelta(seconds=5)

    stored = [c for c in client.get("/changes?min_pct=0", headers=AUTH).json() if c["change_id"] == change["change_id"]][0]
    assert stored["status"] == "approved"
    assert stored["decided_at"] == body["decided_at"] and stored["channel"] == "api"

    again = client.post(f"/approvals/{change['change_id']}", json={"decision": "reject"}, headers=AUTH)
    assert again.status_code == 409


def test_approval_rejects_bad_decision_and_info_changes(loaded, client):
    info = client.get("/changes?min_pct=0&status=info", headers=AUTH).json()[0]
    assert client.post(f"/approvals/{info['change_id']}", json={"decision": "approve"}, headers=AUTH).status_code == 409
    pending = client.get("/changes?min_pct=0&status=pending", headers=AUTH).json()[0]
    assert client.post(f"/approvals/{pending['change_id']}", json={"decision": "maybe"}, headers=AUTH).status_code == 422


def test_best_supplier_per_product(client, conn):
    # Возьмём товар, который есть у S1 (рубли) и у S3 (евро), и дадим S3 цену дешевле в рублях.
    row = conn.execute(
        "SELECT a.product_id, a.supplier_sku AS s1, b.supplier_sku AS s3 FROM supplier_sku_map a "
        "JOIN supplier_sku_map b ON a.product_id = b.product_id "
        "WHERE a.supplier_id = 'S1' AND b.supplier_id = 'S3' LIMIT 1").fetchone()
    assert row is not None
    post_csv(client, "S1", f"Артикул;Цена\n{row['s1']};1000\n")
    post_csv(client, "S3", f"SKU,Price,Currency\n{row['s3']},10,EUR\n")       # 980 ₽
    best = {b["product_id"]: b for b in client.get("/best-suppliers", headers=AUTH).json()}
    assert best[row["product_id"]]["best_supplier_id"] == "S3"
    assert best[row["product_id"]]["best_price_rub"] == 980.0
    assert best[row["product_id"]]["offers"] == 2

    # S3 поднимает цену до 11 EUR (1078 ₽) — теперь дешевле S1
    post_csv(client, "S3", f"SKU,Price,Currency\n{row['s3']},11,EUR\n")
    best = {b["product_id"]: b for b in client.get("/best-suppliers", headers=AUTH).json()}
    assert best[row["product_id"]]["best_supplier_id"] == "S1"


def test_export_xlsx_has_three_sheets(loaded, client):
    upload_id = loaded[4]["upload_id"]  # S1, неделя 2
    resp = client.get(f"/export/{upload_id}.xlsx", headers=AUTH)
    assert resp.status_code == 200
    wb = load_workbook(BytesIO(resp.content))
    assert wb.sheetnames == ["Принято", "Отклонено", "Изменения"]
    assert wb["Принято"].max_row - 1 == loaded[4]["accepted_count"]
    assert wb["Отклонено"].max_row - 1 == loaded[4]["rejected_count"]
    assert wb["Изменения"].max_row - 1 == loaded[4]["changes_count"]


def test_panel_requires_login_and_shows_report(loaded, client):
    resp = client.get("/ui", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"].startswith("/login")
    assert client.post("/login", data={"token": "wrong"}).status_code == 401
    client.post("/login", data={"token": "test-token", "next": "/ui"})
    page = client.get(f"/ui/uploads/{loaded[4]['upload_id']}")
    assert page.status_code == 200
    assert "Изменения цены больше 5%" in page.text
    assert client.get("/ui/changes?min_pct=5").status_code == 200


def test_test_run_does_not_write_to_production_log():
    # BUG-001: логи тестов попадали в var/pricehub.log рабочего сервера
    import logging
    from app.config import ROOT
    prod_log = str(ROOT / "var")
    files = [h.baseFilename for h in logging.getLogger().handlers if hasattr(h, "baseFilename")]
    assert files, "файловый лог должен быть настроен"
    assert not any(f.startswith(prod_log) for f in files)


def test_partial_price_list_is_flagged_and_does_not_replace_baseline(loaded, client):
    # BUG-002: файл с одной строкой становился "последним прайсом" поставщика
    s1_week2 = loaded[4]
    partial = post_csv(client, "S1", "Артикул;Цена\nTL-1014;2000\n")
    assert partial["warning"] and "неполный" in partial["warning"]
    report = client.get(f"/uploads/{partial['upload_id']}/report", headers=AUTH).json()
    assert report["warning"] == partial["warning"]
    assert report["missing_products"] == []          # не объявляем 109 товаров пропавшими
    # лучший поставщик по-прежнему видит полный прайс S1 недели 2
    best = client.get("/best-suppliers", headers=AUTH).json()
    s1_offers = [b for b in best if b["best_supplier_id"] == "S1"]
    assert len(s1_offers) > 1
    # следующий полный прайс сравнивается с полным прайсом недели 2, а не с обрубком
    again = upload(client, "S1_week2.csv")
    report = client.get(f"/uploads/{again['upload_id']}/report", headers=AUTH).json()
    assert report["prev_upload_id"] == s1_week2["upload_id"]
    assert report["warning"] is None


def test_demo_data_loads_once(conn, settings):
    from app import service
    from tests.conftest import PRICES
    assert service.load_demo(conn, settings, PRICES) == 8
    assert service.load_demo(conn, settings, PRICES) == 0
    assert conn.execute("SELECT SUM(rejected_count) FROM uploads").fetchone()[0] == 23
