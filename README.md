# PriceHub

Сервис обработки прайсов поставщиков для продавца на маркетплейсе.

Каждую неделю поставщики присылают прайсы в разных форматах: CSV с точкой с запятой в Windows-1251, XLSX с колонкой «Цена опт.», цены в евро и долларах. PriceHub принимает файл через веб-панель или Telegram-бот и:

- приводит колонки к трём полям (артикул, цена, валюта) по словарю синонимов и переводит цены в рубли;
- отклоняет битые строки с кодом причины и номером строки в файле;
- сопоставляет артикулы поставщика с каталогом;
- сравнивает цены с прошлым прайсом этого поставщика и показывает изменения больше 5%;
- рост цены больше 15% отправляет на согласование кнопками «Принять» / «Отклонить» в боте или в панели;
- находит лучшего поставщика по каждому товару;
- выгружает результат в XLSX (листы Принято, Отклонено, Изменения).

![Отчёт по загрузке](docs/screenshots/report.jpg)

| Загрузки | Изменения цен |
|---|---|
| ![Загрузки](docs/screenshots/uploads.jpg) | ![Изменения](docs/screenshots/changes.jpg) |

## Быстрый старт

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # задайте PRICEHUB_TOKEN
python -m pytest              # 37 тестов
PRICEHUB_LOAD_DEMO=1 uvicorn app.main:get_app --factory --port 8000
```

Панель: http://localhost:8000/ui (вход по токену из `.env`), документация API: http://localhost:8000/docs.

Через Docker:

```bash
docker build -t pricehub .
docker run -p 8000:8000 -e PRICEHUB_TOKEN=... -e PRICEHUB_LOAD_DEMO=1 pricehub
```

## Демо-данные

`data/generate.py` с фиксированным seed создаёт каталог на 300 товаров, таблицу соответствий артикулов и по два прайса (неделя 1 и неделя 2) для четырёх поставщиков в четырёх разных форматах. В прайсы заложены дефекты в известном количестве, тесты сверяют с ними результат:

| Что заложено | Сколько | Что находит PriceHub |
|---|---|---|
| Битые строки | 23 (7 без артикула, 6 с ценой-текстом, 4 с нулевой или отрицательной ценой, 6 дублей) | 23, по тем же кодам |
| Артикулы без соответствия в каталоге | 11 | 11 |
| Изменения цены больше 5% | 17 | 17 |
| Из них рост больше 15% | 6 | 6 на согласование |

## API

Все запросы, кроме `/health`, с заголовком `Authorization: Bearer <PRICEHUB_TOKEN>`.

| Метод | Путь | Что делает |
|---|---|---|
| POST | `/uploads` | файл и `supplier_id`, в ответе `upload_id`, `accepted_count`, `rejected_count` и др. |
| GET | `/uploads` | список загрузок |
| GET | `/uploads/{id}/report` | отчёт: отклонённые по причинам, несопоставленные, изменения, новые и пропавшие товары, лучший поставщик |
| GET | `/uploads/{id}/rejected` | отклонённые строки с номером строки и кодом причины |
| GET | `/changes?min_pct=5` | изменения цены по модулю больше порога, фильтр `status` |
| POST | `/approvals/{change_id}` | `{"decision": "approve"}` или `"reject"` |
| GET | `/best-suppliers` | лучший поставщик по каждому товару |
| GET | `/export/{id}.xlsx` | XLSX: Принято, Отклонено, Изменения |
| GET | `/health` | состояние сервиса, базы и бота |

```bash
curl -H "Authorization: Bearer $PRICEHUB_TOKEN" -F supplier_id=S1 -F file=@data/prices/S1_week1.csv localhost:8000/uploads
```

## Устройство

```
app/ingest.py    чтение CSV/XLSX, поиск строки заголовка, словарь синонимов колонок
app/validate.py  проверки строк, коды причин, разбор цен вида «1 234,50»
app/match.py     сопоставление с каталогом через supplier_sku_map
app/report.py    изменения цены, новые/пропавшие товары, лучший поставщик
app/service.py   сценарии целиком: обработать загрузку, записать решение
app/bot.py       Telegram-бот (polling)
app/main.py      FastAPI: API и страницы панели (Jinja2)
app/db.py        SQLite: схема и начальная загрузка каталога
```

Стек: Python 3.12, FastAPI, SQLite, Jinja2, openpyxl, PyYAML, python-telegram-bot, pytest, GitHub Actions, Docker.

## Документы

- [USER_GUIDE](docs/USER_GUIDE.md): инструкция для менеджера по закупкам
- [RUNBOOK](docs/RUNBOOK.md): как развернуть, перезапустить, где логи, что делать, если бот молчит
- [DECISIONS](docs/DECISIONS.md): почему SQLite, почему polling и другие решения
- [BACKLOG](docs/BACKLOG.md): что дальше, по MoSCoW
- [BUGLOG](docs/BUGLOG.md): найденные ошибки, как нашёл причину и какой тест их ловит
