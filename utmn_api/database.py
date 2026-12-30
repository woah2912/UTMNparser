"""Контракт API с SQLite. Обновление существующей БД выполняет CLI парсера."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from utmn_db.database import Database
from utmn_db.migrations import SCHEMA_VERSION as VERSION
from utmn_parser.config import Config

COLUMNS = {
    "reports": "id user_id title date_from date_to created_at parameters summary",
    "report_objects": "report_id object_id",
    "report_articles": "report_id article_id",
    "users": "id username name role active password_hash session_hash session_expires last_login",
    "sources": "id name type url active monitoring_method",
    "articles": "id url source title lead text published_at collected_at text_hash sentiment subtitle dup_group",
    "article_topics": "article_id topic position score",
    "objects": "id name role",
    "object_variants": "id object_id variant",
    "mentions": "id article_id object_id field start_offset context object_main_role",
    "checkpoints": "source last_successful_date",
    "runs": "id started_at finished_at status details",
}


@contextmanager
def connect(path: Path, *, write=False):
    mode = "rw" if write else "ro"
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def prepare(path: Path, config: Config):
    initialize = not path.exists() or path.stat().st_size == 0
    if not initialize:
        with connect(path) as db:
            initialize = 14 <= db.execute("PRAGMA user_version").fetchone()[0] < VERSION
    if initialize:
        Database(path, config.sources, config.keywords)
    with connect(path) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != VERSION:
            raise RuntimeError(f"API ожидает схему SQLite {VERSION}, обнаружена версия {version}. Проверьте миграции.")
        for table, columns in COLUMNS.items():
            actual = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            if set(columns.split()) != actual:
                raise RuntimeError(f"Схема {table} расходится с версией {VERSION}: {actual ^ set(columns.split())}")
