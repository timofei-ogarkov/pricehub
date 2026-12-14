"""Telegram-бот PriceHub (polling).

Что умеет:
- принимает прайс файлом (CSV или XLSX), спрашивает поставщика кнопками,
  если его нет в подписи к файлу;
- присылает итог загрузки и ссылку на отчёт;
- на каждый рост цены выше порога присылает карточку с кнопками
  «Принять» и «Отклонить», решение пишется в таблицу approvals.

Бот отвечает только чатам из TELEGRAM_ALLOWED_CHAT_IDS. Команда /id работает
для всех: она нужна, чтобы узнать свой id и вписать его в .env.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from pathlib import PurePath

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

from app import service
from app.db import connect

log = logging.getLogger("pricehub.bot")

ALLOWED_SUFFIXES = {".csv", ".xlsx"}


def fmt_rub(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def approval_text(change: dict) -> str:
    return (
        f"<b>Рост цены {change['change_pct']:+.1f}%</b> — нужно решение\n"
        f"Поставщик: {html.escape(change['supplier_name'])} ({change['supplier_id']})\n"
        f"Товар: {change['product_id']} · {html.escape(change['product_name'])}\n"
        f"Артикул поставщика: {html.escape(change['supplier_sku'])}\n"
        f"Было {fmt_rub(change['old_price_rub'])} → стало {fmt_rub(change['new_price_rub'])}\n"
        f"Загрузка #{change['upload_id']}"
    )


def approval_keyboard(change_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Принять", callback_data=f"ap:{change_id}:approve"),
        InlineKeyboardButton("❌ Отклонить", callback_data=f"ap:{change_id}:reject"),
    ]])


def parse_supplier(caption: str | None, suppliers: dict[str, dict]) -> str | None:
    """Ищет поставщика в подписи к файлу: по коду (S1) или по названию."""
    if not caption:
        return None
    text = caption.strip().lower()
    for sid in suppliers:
        if re.search(rf"\b{re.escape(sid.lower())}\b", text):
            return sid
    for sid, info in suppliers.items():
        if info["name"].lower() in text:
            return sid
    return None


def summary_text(result: dict, report_url: str) -> str:
    lines = [
        f"Загрузка #{result['upload_id']} обработана ({result['supplier_id']}).",
        f"Принято строк: {result['accepted_count']}, отклонено: {result['rejected_count']}.",
        f"Нет в таблице соответствий: {result['unmatched_count']}.",
        f"Изменений цены больше порога: {result['changes_count']}.",
    ]
    if result.get("warning"):
        lines.append(f"⚠️ {result['warning']}")
    if result["pending_approvals"]:
        lines.append(f"Ждут согласования: {result['pending_approvals']} — карточки ниже.")
    lines.append(f"Отчёт: {report_url}")
    return "\n".join(lines)


class TelegramNotifier:
    """Отправляет карточки согласования. Используется и ботом, и веб-загрузкой."""

    status = "running"

    def __init__(self, application: Application, settings):
        self.app = application
        self.settings = settings

    async def upload_processed(self, upload_id: int, chat_id: int | None = None) -> None:
        target = chat_id or self.settings.telegram_notify_chat_id
        if target is None:
            return
        changes = await asyncio.to_thread(self._pending, upload_id)
        if chat_id is None and changes:
            await self.app.bot.send_message(
                target, f"Новая загрузка #{upload_id} через панель: {len(changes)} изменений ждут решения.\n"
                        f"{self.settings.public_base_url}/ui/uploads/{upload_id}")
        for change in changes:
            await self.app.bot.send_message(target, approval_text(change), parse_mode=ParseMode.HTML,
                                            reply_markup=approval_keyboard(change["change_id"]))

    def _pending(self, upload_id: int) -> list[dict]:
        with connect(self.settings.db_path) as conn:
            return service.pending_changes(conn, upload_id)


def build_application(settings) -> Application:
    application = Application.builder().token(settings.telegram_token).build()
    notifier = TelegramNotifier(application, settings)
    application.bot_data["notifier"] = notifier
    application.bot_data["settings"] = settings

    def allowed(update: Update) -> bool:
        chat = update.effective_chat
        return chat is not None and chat.id in settings.telegram_allowed_chat_ids

    async def deny(update: Update) -> None:
        chat_id = update.effective_chat.id if update.effective_chat else "?"
        log.warning("bot_denied chat_id=%s", chat_id)
        if update.effective_message:
            await update.effective_message.reply_text(
                f"Этот чат не подключён к PriceHub. Ваш chat id: {chat_id}. "
                "Попросите администратора добавить его в TELEGRAM_ALLOWED_CHAT_IDS.")

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not allowed(update):
            return await deny(update)
        names = "\n".join(f"{sid} — {s['name']}" for sid, s in settings.suppliers.items())
        await update.message.reply_text(
            "Пришлите прайс файлом CSV или XLSX. В подписи можно указать поставщика (например, S1), "
            f"иначе я спрошу.\n\nПоставщики:\n{names}\n\nПанель: {settings.public_base_url}/ui")

    async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(f"chat id: {update.effective_chat.id}")

    async def process(chat_id: int, user_label: str, supplier_id: str, file_id: str, file_name: str,
                      context: ContextTypes.DEFAULT_TYPE) -> None:
        tg_file = await context.bot.get_file(file_id)
        content = bytes(await tg_file.download_as_bytearray())

        def run():
            with connect(settings.db_path) as conn:
                return service.process_upload(conn, settings, supplier_id, file_name, content,
                                              source="telegram", uploaded_by=user_label)
        try:
            result = await asyncio.to_thread(run)
        except service.ServiceError as exc:
            await context.bot.send_message(chat_id, f"Файл не обработан: {exc.message}")
            return
        url = f"{settings.public_base_url}/ui/uploads/{result['upload_id']}"
        await context.bot.send_message(chat_id, summary_text(result, url))
        await notifier.upload_processed(result["upload_id"], chat_id=chat_id)

    async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not allowed(update):
            return await deny(update)
        doc = update.message.document
        name = doc.file_name or "price"
        if PurePath(name).suffix.lower() not in ALLOWED_SUFFIXES:
            await update.message.reply_text("Нужен файл CSV или XLSX.")
            return
        if doc.file_size and doc.file_size > settings.max_upload_mb * 1024 * 1024:
            await update.message.reply_text(f"Файл больше {settings.max_upload_mb:g} МБ.")
            return
        user = update.effective_user
        label = f"tg:{user.username or user.id}" if user else "tg:unknown"
        supplier_id = parse_supplier(update.message.caption, settings.suppliers)
        if supplier_id:
            await update.message.reply_text(f"Принял, обрабатываю как прайс {supplier_id}…")
            await process(update.effective_chat.id, label, supplier_id, doc.file_id, name, context)
            return
        context.chat_data["pending_file"] = (doc.file_id, name, label)
        buttons = [[InlineKeyboardButton(f"{sid} · {s['name']}", callback_data=f"sup:{sid}")]
                   for sid, s in settings.suppliers.items()]
        await update.message.reply_text("От какого поставщика этот прайс?",
                                        reply_markup=InlineKeyboardMarkup(buttons))

    async def on_supplier_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not allowed(update):
            await query.answer("Чат не подключён", show_alert=True)
            return
        supplier_id = query.data.split(":", 1)[1]
        pending = context.chat_data.pop("pending_file", None)
        if pending is None or supplier_id not in settings.suppliers:
            await query.answer("Файл не найден, пришлите его ещё раз", show_alert=True)
            return
        await query.answer()
        file_id, name, label = pending
        await query.edit_message_text(f"Обрабатываю {name} как прайс {supplier_id}…")
        await process(update.effective_chat.id, label, supplier_id, file_id, name, context)

    async def on_approval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not allowed(update):
            await query.answer("Чат не подключён", show_alert=True)
            return
        _, change_id, decision = query.data.split(":")
        user = update.effective_user
        who = f"tg:{user.username or user.id}" if user else "tg:unknown"

        def run():
            with connect(settings.db_path) as conn:
                return service.decide(conn, int(change_id), decision, who, "telegram")
        try:
            result = await asyncio.to_thread(run)
        except service.ServiceError as exc:
            await query.answer(exc.message, show_alert=True)
            await query.edit_message_reply_markup(None)
            return
        await query.answer("Записал")
        mark = "✅ Принято" if decision == "approve" else "❌ Отклонено"
        await query.edit_message_text(
            f"{query.message.text_html}\n\n<b>{mark}</b>: {html.escape(who)}, {result['decided_at']} UTC",
            parse_mode=ParseMode.HTML)

    async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not allowed(update):
            return await deny(update)
        await update.message.reply_text("Пришлите прайс файлом CSV или XLSX. /start — подсказка.")

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("bot_error %s", context.error, exc_info=context.error)

    application.add_handler(CommandHandler(["start", "help"], cmd_start))
    application.add_handler(CommandHandler("id", cmd_id))
    application.add_handler(MessageHandler(filters.Document.ALL, on_document))
    application.add_handler(CallbackQueryHandler(on_supplier_choice, pattern=r"^sup:"))
    application.add_handler(CallbackQueryHandler(on_approval, pattern=r"^ap:\d+:(approve|reject)$"))
    application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_other))
    application.add_error_handler(on_error)
    return application


async def start_bot(settings):
    """Запускает бота в текущем event loop рядом с FastAPI. Возвращает (application, notifier)."""
    application = build_application(settings)
    await application.initialize()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=False)
    me = await application.bot.get_me()
    log.info("bot_started username=@%s allowed_chats=%s", me.username, sorted(settings.telegram_allowed_chat_ids))
    return application, application.bot_data["notifier"]


async def stop_bot(application: Application) -> None:
    await application.updater.stop()
    await application.stop()
    await application.shutdown()
