from telegram.ext import CallbackQueryHandler

from app.bot import approval_keyboard, approval_text, build_application, parse_supplier, summary_text

SUPPLIERS = {"S1": {"name": "ТексЛайн"}, "S3": {"name": "Milano Pelle"}}


def test_supplier_from_caption():
    assert parse_supplier("прайс s1 на неделю", SUPPLIERS) == "S1"
    assert parse_supplier("Milano pelle, декабрь", SUPPLIERS) == "S3"
    assert parse_supplier("S10", SUPPLIERS) is None
    assert parse_supplier(None, SUPPLIERS) is None


def test_approval_card_has_two_buttons_and_escapes_html():
    change = {"change_id": 7, "change_pct": 25.1, "supplier_name": "A&B <Trade>", "supplier_id": "S4",
              "product_id": "VR-0001", "product_name": "Сумка", "supplier_sku": "AB-1", "old_price_rub": 1000,
              "new_price_rub": 1251, "upload_id": 8}
    text = approval_text(change)
    assert "+25.1%" in text and "A&amp;B &lt;Trade&gt;" in text and "1 251,00 ₽" in text
    buttons = approval_keyboard(7).inline_keyboard[0]
    assert [b.callback_data for b in buttons] == ["ap:7:approve", "ap:7:reject"]


def test_summary_mentions_pending_and_warning():
    result = {"upload_id": 5, "supplier_id": "S1", "accepted_count": 110, "rejected_count": 3,
              "unmatched_count": 0, "changes_count": 5, "pending_approvals": 2, "warning": "Похоже на неполный прайс"}
    text = summary_text(result, "http://x/ui/uploads/5")
    assert "Ждут согласования: 2" in text and "неполный" in text and "http://x/ui/uploads/5" in text


def test_application_registers_approval_handler(settings):
    settings.telegram_token = "123456:TEST-TOKEN-NOT-REAL"
    app = build_application(settings)  # сети не нужно: бот не запускается
    patterns = [h.pattern.pattern for h in app.handlers[0] if isinstance(h, CallbackQueryHandler)]
    assert r"^ap:\d+:(approve|reject)$" in patterns
