# PriceHub: RUNBOOK для сопровождения

## Из чего состоит
Один процесс: FastAPI (панель и API) и Telegram-бот в том же event loop. База SQLite в одном файле. Конфигурация: `config/settings.yaml` (курсы, пороги, поставщики), `config/column_aliases.yaml` (синонимы колонок), секреты в переменных окружения.

| Переменная | Зачем |
|---|---|
| `PRICEHUB_TOKEN` | токен входа в панель и API, без него сервис не стартует |
| `PRICEHUB_DB` | путь к базе, по умолчанию `var/pricehub.db` |
| `PRICEHUB_LOG_DIR` | папка файлового лога, по умолчанию `var` |
| `PRICEHUB_LOAD_DEMO` | `1` = при пустой базе загрузить 8 демо-прайсов |
| `PUBLIC_BASE_URL` | адрес панели для ссылок в сообщениях бота |
| `TELEGRAM_BOT_TOKEN` | токен бота от @BotFather; пусто = бот выключен |
| `TELEGRAM_ALLOWED_CHAT_IDS` | id чатов через запятую, которым бот отвечает |
| `TELEGRAM_NOTIFY_CHAT_ID` | куда слать карточки согласования для загрузок из панели |

## Развернуть на Render (бесплатный тариф)
1. Репозиторий на GitHub → в Render «New → Blueprint» → выбрать репозиторий. Render прочитает `render.yaml` и соберёт `Dockerfile`.
2. В Environment задать `PRICEHUB_TOKEN`, `PUBLIC_BASE_URL` (адрес вида `https://pricehub-xxxx.onrender.com`), при необходимости переменные бота.
3. Дождаться деплоя, открыть `https://.../health`: должно быть `{"status":"ok", ...}`.

Ограничения бесплатного тарифа: диск не сохраняется между деплоями и перезапусками (база создаётся заново, поэтому включён `PRICEHUB_LOAD_DEMO=1`), сервис засыпает через 15 минут без запросов. Пока сервис спит, polling-бот не работает. Сообщения боту Telegram хранит до 24 часов, и бот обработает их, когда сервис проснётся (например, после открытия панели). Для постоянной работы нужен VPS или платный тариф с диском (см. DECISIONS).

## Развернуть на VPS
```bash
git clone <repo> pricehub && cd pricehub
cp .env.example .env && nano .env
docker build -t pricehub .
docker run -d --name pricehub --restart unless-stopped -p 8000:8000 --env-file .env \
  -v pricehub-var:/app/var pricehub
```
Том `pricehub-var` хранит базу и логи между перезапусками.

## Проверить, что сервис жив
```bash
curl https://<адрес>/health
```
- `status: ok`, `db: ok`: всё в порядке.
- `bot: running` бот запущен; `disabled` токена нет; `error` бот не смог стартовать (смотрите лог).
- HTTP 503 и `db: error ...`: база недоступна (нет места, права на файл).

## Где логи
- stdout процесса (Render: вкладка Logs; Docker: `docker logs pricehub`).
- Файл `var/pricehub.log` (ротация по 2 МБ, 3 файла).
- Таблица `events_log` в базе: загрузки, ошибки загрузки, решения по согласованию.

Что искать в логе:
- `request POST /uploads 201 17ms`: каждый запрос с кодом и временем;
- `upload_processed {...}`: итог загрузки;
- `error ...` с трейсбеком: необработанная ошибка, пользователь получил 500;
- `bot_started username=@...` / `bot_start_failed` / `bot_error` / `bot_denied chat_id=...`.

```bash
sqlite3 var/pricehub.db "SELECT ts, level, event, details FROM events_log ORDER BY id DESC LIMIT 20"
```

## Перезапустить
- Render: Manual Deploy → Restart service.
- Docker: `docker restart pricehub`.
- Локально: остановить uvicorn (Ctrl+C) и запустить снова.

## Бот молчит
1. `/health` → поле `bot`. Если `disabled`, не задан `TELEGRAM_BOT_TOKEN`.
2. Если `error`, в логе будет `bot_start_failed` с причиной. Чаще всего это неверный токен: проверьте в @BotFather.
3. Если `running`, но бот не отвечает конкретному человеку: в логе `bot_denied chat_id=...`. Добавьте этот id в `TELEGRAM_ALLOWED_CHAT_IDS` и перезапустите. Свой id можно узнать командой `/id`.
4. На Render free: сервис мог уснуть. Откройте панель, чтобы его разбудить.
5. Два экземпляра с одним токеном: Telegram отдаёт обновления только одному, в логе будет `Conflict: terminated by other getUpdates request`. Остановите лишний.

## Частые задачи
- **Новое название колонки у поставщика**: добавить в `config/column_aliases.yaml`, перезапустить.
- **Новый курс валют**: поправить `currency_rates` в `config/settings.yaml`, перезапустить. Старые загрузки не пересчитываются.
- **Новый поставщик**: добавить в `suppliers` в `settings.yaml` и строки в `data/supplier_sku_map.csv`. Соответствия загружаются из CSV только в пустую базу; в работающую добавлять SQL-запросом в `supplier_sku_map`.
- **Резервная копия**: `sqlite3 var/pricehub.db ".backup var/backup.db"`.
