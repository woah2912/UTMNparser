# Медиамониторинг ТюмГУ

Парсер собирает публикации о ТюмГУ из СМИ и записывает их в SQLite. Локальная модель Qwen оценивает тональность по отношению к университету. Темы-кандидаты определяются по таксономии.

## Структура

```text
utmn_parser/          Командная строка, сбор, обновление и сборка датасета
  config/            Источники, периоды, словари и валидация YAML
  pipeline.py        Обход источников и сборка корпуса
  discovery.py       Поиск ссылок в архивах, лентах и картах сайтов
  extract.py         Извлечение заголовка, даты, лида и текста
  http.py            HTTP-запросы, robots.txt и ограничение частоты
  render.py          Загрузка страниц через Playwright
  monitor.py         Автосбор, контрольные даты и журнал запусков
utmn_db/              Хранение и проверка записей
  database.py        Чтение и запись SQLite, импорт JSONL
  migrations.py      Схема SQLite и миграции
  records.py         Формат статьи и валидация датасета
utmn_nlp/             Анализ публикаций
  relevance.py       Поиск упоминаний по словарю
  topics.py          Темы-кандидаты по ключевым словам
  sentiment.py       Анализ и проверка цитаты через локальную Qwen
data/
  database/          Рабочая SQLite и служебные файлы WAL
  raw/               Сырые записи по источникам
  state/             Журналы обхода и блокировки
  articles.jsonl     Итоговая выгрузка
logs/                 Журналы запуска
reports/              Статистика сбора и валидации датасета
```

Команды запускаются из корня проекта через `python -m utmn_parser`. SQLite, рабочий корпус и отчёты сборщика хранятся локально.

## Установка

Python 3.10 или новее. Контейнер использует Python 3.12.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m utmn_parser --help
```

На Linux путь к интерпретатору в виртуальном окружении — `.venv/bin/python`. Для источников с
`render: js` и ручной диагностики через `extract --js` установите браузерные зависимости отдельно.

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

## Сбор публикаций

В командах ниже `python` обозначает интерпретатор виртуального окружения.

```bash
python -m utmn_parser check
python -m utmn_parser run --stage regional --from 2026-11-09 --to 2026-11-24
python -m utmn_parser run --extended --stage all
python -m utmn_parser update
python -m utmn_parser worker
```

- `check` проверяет доступность источников и записывает результат в `reports/sources_check.md`.
- `run` загружает статьи, обновляет SQLite, формирует JSONL и статистику сбора. Для одного источника укажите его ID через `--sources`, например `--sources ria`.
- `crawl` выполняет только загрузку. `build` собирает датасет из сохранённых данных без запросов к СМИ. `validate` проверяет выгрузку JSONL.
- `update` выполняет один цикл дозагрузки до текущей даты. Начало рассчитывается по последнему успешному сбору отдельно для каждого источника.
- `worker` повторяет дозагрузку по расписанию. Интервал задан в `settings.yaml`, по умолчанию 30 минут. Одновременно используйте один экземпляр сборщика на рабочую базу.

Базовый и расширенный диапазоны заданы явно в `utmn_parser/config/settings.yaml`. Флаг `--extended` выбирает расширенный диапазон, а `--from` и `--to` позволяют задать даты вручную. Часовой пояс дат публикации — Екатеринбург.

Список СМИ, способы обхода архивов и настройки извлечения находятся в `sources.yaml`. Словарь отбора по ТюмГУ находится в `keywords.yaml`, темы — в `taxonomy.yaml`. Для своего набора YAML передайте `--config путь_к_каталогу` перед подкомандой.

Основной текст статей извлекает Trafilatura. В сырых данных `data/raw/` способ извлечения
записывается в поле `body_method`. Заголовок, дата и автор извлекаются из HTML и метаданных страницы.

В `data/state/` хранятся журналы обработанных URL и результаты последнего обхода по каждому
источнику. Сборщик использует их при повторном запуске. Там же находятся файлы блокировок,
которые предотвращают одновременный запуск двух сборщиков.

## SQLite

Рабочий файл по умолчанию — `data/database/monitoring.sqlite3`. В нём хранятся публикации, источники, объекты мониторинга, варианты их названий, найденные упоминания, оценки модели и история сбора. При обновлении существующего проекта сборщик найдёт базу по прежнему пути `data/monitoring.sqlite3`, пока она лежит там.

```bash
python -m utmn_parser db-migrate
python -m utmn_parser db-import
python -m sqlite3 data/database/monitoring.sqlite3 "SELECT source, count(*) FROM articles GROUP BY source;"
```

`db-migrate` обновляет схему существующей базы. `db-import` импортирует `data/articles.jsonl`, если файл есть. Команда `python -m sqlite3` доступна в Python 3.12 и новее. Для переноса собранного корпуса вместе с оценками Qwen используйте копию SQLite. При работающем сборщике сделайте её через SQLite Backup API или сначала остановите процесс.

Публикации хранятся по своим URL. Поля `text_hash`, `dup_group` и `similar_articles` отмечают точные и похожие перепечатки.

## Тональность через локальную Qwen

Запустите `llama-server` с моделью Qwen3‑8B в формате GGUF. Пример команды для уже установленного llama.cpp:

```powershell
llama-server -m "Qwen3-8B-Q4_K_M.gguf" --host 127.0.0.1 --port 8081 --ctx-size 4096 --parallel 1 --reasoning off --no-webui
```

В другом терминале из корня проекта:

```powershell
.\.venv\Scripts\python.exe -m utmn_parser analyze-sentiment --limit 20
```

Порт можно задать через `--port`, а конкретную публикацию — через `--article-id`. Оценка и проверочная цитата записываются в `sentiment_predictions`. Ручная оценка хранится отдельно в `articles.sentiment`. Веса модели и исполняемый файл llama.cpp устанавливаются отдельно.

## Docker

```bash
docker compose up -d --build --remove-orphans
docker compose logs -f parser
docker compose stop parser
```

Compose запускает автосборщик. Обычный образ рассчитан на статические источники. Для сборки образа
с Chromium задайте переменную окружения `UTMN_INSTALL_BROWSER=1`. SQLite, выгрузки и журналы
доступны в папках `data/`, `reports/` и `logs/` на компьютере. Модель запускается отдельно на
хосте и анализирует эту же базу через локальную команду Python.
