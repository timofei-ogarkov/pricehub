"""PriceHub: маршруты FastAPI (API и страницы панели)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import logging.handlers
import time
import traceback
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app import report, service
from app.config import ROOT, Settings, load_settings
from app.db import connect, init_db, log_event
from app.export import build_xlsx

VERSION = "0.1.0"
COOKIE = "pricehub_session"
log = logging.getLogger("pricehub")


def setup_logging(log_dir: Path) -> None:
    root = logging.getLogger()
    if getattr(root, "_pricehub_configured", False):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    root.addHandler(stream)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / "pricehub.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError:
        pass  # на хостинге без записи на диск хватит stdout
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # иначе бот пишет каждый запрос к Telegram
    root._pricehub_configured = True


class NullNotifier:
    """Заглушка, когда бот выключен."""

    status = "disabled"

    async def upload_processed(self, upload_id: int, chat_id: int | None = None) -> None:
        return None


class ApprovalIn(BaseModel):
    decision: str


def create_app(settings: Settings | None = None, notifier=None, start_bot: bool = True) -> FastAPI:
    settings = settings or load_settings()
    if not settings.token:
        raise RuntimeError("PRICEHUB_TOKEN не задан: укажите его в .env или переменных окружения")
    log_dir = Path(settings.log_dir)
    setup_logging(log_dir if log_dir.is_absolute() else ROOT / log_dir)
    db_path = settings.db_path
    session_value = hmac.new(settings.token.encode(), b"pricehub-session", hashlib.sha256).hexdigest()
    tz = ZoneInfo(settings.timezone)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(db_path, settings, ROOT)
        if settings.load_demo:
            with connect(db_path) as conn:
                loaded = service.load_demo(conn, settings, ROOT / "data" / "prices")
            log.info("demo_loaded uploads=%s", loaded)
        app.state.notifier = notifier or NullNotifier()
        bot_app = None
        if notifier is None and start_bot and settings.telegram_token:
            from app.bot import start_bot as run_bot
            try:
                bot_app, app.state.notifier = await run_bot(settings)
            except Exception:
                log.exception("bot_start_failed")
                app.state.notifier = NullNotifier()
                app.state.notifier.status = "error"
        log.info("startup version=%s db=%s bot=%s", VERSION, db_path, app.state.notifier.status)
        yield
        if bot_app is not None:
            from app.bot import stop_bot
            await stop_bot(bot_app)

    app = FastAPI(title="PriceHub", version=VERSION, lifespan=lifespan)
    templates = Jinja2Templates(directory=str(ROOT / "templates"))

    def localtime(value: str | None) -> str:
        if not value:
            return ""
        return datetime.fromisoformat(value).astimezone(tz).strftime("%d.%m.%Y %H:%M")

    def rub(value) -> str:
        if value is None:
            return ""
        return f"{value:,.2f}".replace(",", " ").replace(".", ",")

    templates.env.filters["localtime"] = localtime
    templates.env.filters["rub"] = rub
    templates.env.globals["suppliers"] = settings.suppliers

    # ---------- логи запросов и ошибок ----------
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            log.error("error %s %s %s\n%s", request.method, request.url.path, exc, traceback.format_exc())
            try:
                with connect(db_path) as conn:
                    log_event(conn, "unhandled_error", {"path": request.url.path, "error": repr(exc)}, level="ERROR")
            except Exception:
                pass
            response = JSONResponse({"code": "INTERNAL_ERROR", "message": "Внутренняя ошибка, подробности в логе"},
                                    status_code=500)
        ms = (time.perf_counter() - started) * 1000
        if request.url.path != "/health":
            log.info("request %s %s %s %.0fms", request.method, request.url.path, response.status_code, ms)
        return response

    @app.exception_handler(service.ServiceError)
    async def service_error(request: Request, exc: service.ServiceError):
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)

    # ---------- авторизация: одна учётка, токен из .env ----------
    def is_authed(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer ") and hmac.compare_digest(header[7:].strip(), settings.token):
            return True
        return hmac.compare_digest(request.cookies.get(COOKIE, ""), session_value)

    def require_api(request: Request) -> str:
        if not is_authed(request):
            raise HTTPException(401, detail="Нужен токен: заголовок Authorization: Bearer <PRICEHUB_TOKEN>")
        return "owner"

    class NeedLogin(Exception):
        pass

    @app.exception_handler(NeedLogin)
    async def need_login(request: Request, exc: NeedLogin):
        return RedirectResponse(f"/login?next={quote(request.url.path)}", status_code=303)

    def require_ui(request: Request) -> str:
        if not is_authed(request):
            raise NeedLogin()
        return "owner"

    def db_call(fn, *args, **kwargs):
        with connect(db_path) as conn:
            return fn(conn, *args, **kwargs)

    # ---------- API ----------
    @app.get("/health")
    def health(request: Request):
        try:
            with connect(db_path) as conn:
                conn.execute("SELECT 1 FROM uploads LIMIT 1").fetchall()
            db_status = "ok"
        except Exception as exc:
            db_status = f"error: {exc}"
        status = "ok" if db_status == "ok" else "degraded"
        notifier_obj = getattr(request.app.state, "notifier", None)
        return JSONResponse(
            {"status": status, "version": VERSION, "db": db_status,
             "bot": getattr(notifier_obj, "status", "disabled")},
            status_code=200 if status == "ok" else 503,
        )

    async def _upload(request: Request, supplier_id: str, file: UploadFile, source: str, who: str) -> dict:
        content = await file.read()
        result = await run_in_threadpool(db_call, service.process_upload, settings, supplier_id.strip().upper(),
                                         file.filename or "upload", content, source, who)
        try:
            await request.app.state.notifier.upload_processed(result["upload_id"])
        except Exception:
            log.exception("notify_failed upload_id=%s", result["upload_id"])
        return result

    @app.post("/uploads", status_code=201)
    async def api_upload(request: Request, supplier_id: str = Form(...), file: UploadFile = File(...),
                         user: str = Depends(require_api)):
        return await _upload(request, supplier_id, file, "api", user)

    @app.get("/uploads")
    def api_uploads(user: str = Depends(require_api)):
        return db_call(lambda c: [dict(r) for r in c.execute(
            "SELECT upload_id, supplier_id, filename, source, uploaded_at, total_rows, accepted_count, "
            "rejected_count, unmatched_count FROM uploads ORDER BY upload_id DESC").fetchall()])

    @app.get("/uploads/{upload_id}/report")
    def api_report(upload_id: int, user: str = Depends(require_api)):
        data = db_call(report.build_report, upload_id, settings.report_threshold_pct)
        if data is None:
            raise HTTPException(404, detail="Загрузка не найдена")
        data.pop("reason_text", None)
        return data

    @app.get("/uploads/{upload_id}/rejected")
    def api_rejected(upload_id: int, user: str = Depends(require_api)):
        def q(conn):
            if conn.execute("SELECT 1 FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone() is None:
                raise HTTPException(404, detail="Загрузка не найдена")
            return [dict(r) for r in conn.execute(
                "SELECT row_num, reason_code, raw_sku, raw_price FROM rejected_rows "
                "WHERE upload_id = ? ORDER BY row_num", (upload_id,)).fetchall()]
        return db_call(q)

    @app.get("/changes")
    def api_changes(min_pct: float | None = None, status: str | None = None, upload_id: int | None = None,
                    user: str = Depends(require_api)):
        threshold = settings.report_threshold_pct if min_pct is None else min_pct
        return db_call(report.list_changes, threshold, upload_id=upload_id, status=status)

    @app.post("/approvals/{change_id}")
    def api_approve(change_id: int, body: ApprovalIn, user: str = Depends(require_api)):
        return db_call(service.decide, change_id, body.decision, "api:owner", "api")

    @app.get("/best-suppliers")
    def api_best(user: str = Depends(require_api)):
        return db_call(report.best_suppliers)

    @app.get("/export/{upload_id}.xlsx")
    def api_export(upload_id: int, user: str = Depends(require_api)):
        def q(conn):
            if conn.execute("SELECT 1 FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone() is None:
                raise HTTPException(404, detail="Загрузка не найдена")
            return build_xlsx(conn, upload_id, settings.report_threshold_pct)
        data = db_call(q)
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="pricehub_upload_{upload_id}.xlsx"'},
        )

    # ---------- панель ----------
    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui", status_code=303)

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page(request: Request, next: str = "/ui", error: str = ""):
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": error})

    @app.post("/login", include_in_schema=False)
    def login(request: Request, token: str = Form(...), next: str = Form("/ui")):
        if not hmac.compare_digest(token.strip(), settings.token):
            return templates.TemplateResponse(request, "login.html", {"next": next, "error": "Неверный токен"},
                                              status_code=401)
        target = next if next.startswith("/") and not next.startswith("//") else "/ui"
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(COOKIE, session_value, httponly=True, samesite="lax", max_age=30 * 24 * 3600,
                            secure=request.url.scheme == "https")
        return response

    @app.post("/logout", include_in_schema=False)
    def logout():
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE)
        return response

    @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
    def ui_index(request: Request, error: str = "", user: str = Depends(require_ui)):
        def q(conn):
            uploads = [dict(r) for r in conn.execute(
                "SELECT u.*, s.name AS supplier_name, "
                "(SELECT COUNT(*) FROM price_changes pc WHERE pc.upload_id = u.upload_id AND pc.status = 'pending') "
                "AS pending FROM uploads u JOIN suppliers s USING (supplier_id) ORDER BY upload_id DESC").fetchall()]
            pending = conn.execute("SELECT COUNT(*) FROM price_changes WHERE status = 'pending'").fetchone()[0]
            return uploads, pending
        uploads, pending = db_call(q)
        return templates.TemplateResponse(request, "index.html",
                                          {"uploads": uploads, "pending": pending, "error": error})

    @app.post("/ui/upload", include_in_schema=False)
    async def ui_upload(request: Request, supplier_id: str = Form(...), file: UploadFile = File(...),
                        user: str = Depends(require_ui)):
        try:
            result = await _upload(request, supplier_id, file, "web", "web:owner")
        except service.ServiceError as exc:
            uploads_error = f"{file.filename}: {exc.message}"
            return RedirectResponse(f"/ui?error={quote(uploads_error)}", status_code=303)
        return RedirectResponse(f"/ui/uploads/{result['upload_id']}", status_code=303)

    @app.get("/ui/uploads/{upload_id}", response_class=HTMLResponse, include_in_schema=False)
    def ui_report(request: Request, upload_id: int, user: str = Depends(require_ui)):
        data = db_call(report.build_report, upload_id, settings.report_threshold_pct)
        if data is None:
            raise HTTPException(404, detail="Загрузка не найдена")
        rejected = db_call(lambda c: [dict(r) for r in c.execute(
            "SELECT row_num, reason_code, raw_sku, raw_price FROM rejected_rows WHERE upload_id = ? ORDER BY row_num",
            (upload_id,)).fetchall()])
        return templates.TemplateResponse(request, "report.html", {"r": data, "rejected": rejected})

    @app.get("/ui/changes", response_class=HTMLResponse, include_in_schema=False)
    def ui_changes(request: Request, min_pct: float | None = None, status: str = "",
                   user: str = Depends(require_ui)):
        threshold = settings.report_threshold_pct if min_pct is None else min_pct
        changes = db_call(report.list_changes, threshold, status=status or None)
        return templates.TemplateResponse(request, "changes.html",
                                          {"changes": changes, "min_pct": threshold, "status": status})

    @app.post("/ui/approvals/{change_id}", include_in_schema=False)
    def ui_approve(request: Request, change_id: int, decision: str = Form(...), back: str = Form("/ui/changes"),
                   user: str = Depends(require_ui)):
        try:
            db_call(service.decide, change_id, decision, "web:owner", "web")
        except service.ServiceError as exc:
            log.info("approval_refused change_id=%s code=%s", change_id, exc.code)
        target = back if back.startswith("/") and not back.startswith("//") else "/ui/changes"
        return RedirectResponse(target, status_code=303)

    return app


def get_app() -> FastAPI:
    """Точка входа для uvicorn: uvicorn app.main:get_app --factory"""
    return create_app()
