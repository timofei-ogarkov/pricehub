import tempfile
from pathlib import Path

from app.validate import AcceptedRow
from app.match import load_sku_map, match_rows
from tests.conftest import AUTH, DATA, EXPECTED, upload


def test_generated_dataset_has_23_rejected_rows(loaded, client):
    assert sum(r["rejected_count"] for r in loaded) == 23 == EXPECTED["rejected_total"]
    by_reason = {}
    for r in loaded:
        for row in client.get(f"/uploads/{r['upload_id']}/rejected", headers=AUTH).json():
            by_reason[row["reason_code"]] = by_reason.get(row["reason_code"], 0) + 1
    assert by_reason == EXPECTED["rejected_by_reason"]
    assert by_reason == {"MISSING_SKU": 7, "PRICE_NOT_NUMBER": 6, "PRICE_NOT_POSITIVE": 4, "DUPLICATE_SKU": 6}


def test_matches_supplier_sku_via_map(conn):
    sku_map = load_sku_map(conn, "S1")
    assert len(sku_map) == 120
    known_sku, product_id = next(iter(sku_map.items()))
    rows = [AcceptedRow(2, known_sku, 100, "RUB", 100), AcceptedRow(3, "TL-0000", 100, "RUB", 100)]
    matched, unmatched = match_rows(rows, sku_map)
    assert matched == {2: product_id, 3: None}
    assert [r.supplier_sku for r in unmatched] == ["TL-0000"]


def test_unmatched_skus_count_is_11(loaded, client):
    assert sum(r["unmatched_count"] for r in loaded) == 11 == EXPECTED["unmatched_total"]
    skus = set()
    for r in loaded:
        report = client.get(f"/uploads/{r['upload_id']}/report", headers=AUTH).json()
        skus |= {u["supplier_sku"] for u in report["unmatched"]}
    assert len(skus) == 11


def test_price_changes_above_5_percent_count_is_17(loaded, client):
    changes = client.get("/changes?min_pct=5", headers=AUTH).json()
    assert len(changes) == 17 == EXPECTED["changes_above_5_pct"]
    assert all(abs(c["change_pct"]) > 5 for c in changes)
    assert sum(r["changes_count"] for r in loaded) == 17


def test_change_above_15_percent_requires_approval(loaded, client, notifier):
    changes = client.get("/changes?min_pct=0", headers=AUTH).json()
    pending = [c for c in changes if c["requires_approval"]]
    assert len(pending) == 6 == EXPECTED["changes_above_15_pct"]
    assert all(c["change_pct"] > 15 and c["status"] == "pending" for c in pending)
    assert all(not c["requires_approval"] for c in changes if c["change_pct"] <= 15)
    assert sum(r["pending_approvals"] for r in loaded) == 6
    assert notifier.calls == [r["upload_id"] for r in loaded]  # бот узнаёт о каждой загрузке


def test_new_and_missing_products_in_report(loaded, client):
    second_week = loaded[4:]
    for r in second_week:
        report = client.get(f"/uploads/{r['upload_id']}/report", headers=AUTH).json()
        assert len(report["new_products"]) == EXPECTED["new_products_per_supplier"]
        assert len(report["missing_products"]) == EXPECTED["missing_products_per_supplier"]


def test_generator_is_deterministic():
    from data import generate
    with tempfile.TemporaryDirectory() as tmp:
        generate.main(Path(tmp))
        for name in ("catalog.csv", "supplier_sku_map.csv", "prices/S1_week1.csv", "prices/S3_week2.csv"):
            assert (Path(tmp) / name).read_bytes() == (DATA / name).read_bytes(), name
