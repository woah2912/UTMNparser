"""SQLite schema and the first migration of the monitoring catalogue."""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .schema import LEGACY_SENTIMENT_FIELDS


SCHEMA_VERSION = 4
UTMN_ID = "utmn"
UTMN_NAME = "Тюменский государственный университет"
UTMN_VARIANTS = ("ТюмГУ", UTMN_NAME, "Тюменский госуниверситет", "UTMN", "utmn.ru")
ARTICLE_COLUMNS = (
    "id, url, source, source_name, title, lead, text, published_at, published_ts, "
    "collected_at, author, text_hash, sentiment, topic, topic_primary, payload, updated_at"
)

ARTICLES = """
    CREATE TABLE {table} (
        id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE,
        source TEXT NOT NULL REFERENCES sources(id), source_name TEXT NOT NULL,
        title TEXT NOT NULL, lead TEXT NOT NULL, text TEXT NOT NULL,
        published_at TEXT NOT NULL, published_ts REAL NOT NULL,
        collected_at TEXT NOT NULL, author TEXT, text_hash TEXT NOT NULL,
        sentiment TEXT, topic TEXT, topic_primary TEXT,
        payload TEXT NOT NULL, updated_at TEXT NOT NULL
    )
"""


def article_revision(title: str, lead: str, text: str) -> str:
    payload = json.dumps([title, lead, text], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

SCHEMA = (
    "CREATE INDEX IF NOT EXISTS articles_date ON articles(published_ts DESC, id)",
    "CREATE INDEX IF NOT EXISTS articles_source_date ON articles(source, published_ts DESC)",
    "CREATE INDEX IF NOT EXISTS articles_hash ON articles(text_hash)",
    """CREATE TABLE IF NOT EXISTS checkpoints(source TEXT PRIMARY KEY, day TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS worker_state(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS runs(
           id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
           status TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}'
       )""",
    """CREATE TABLE objects(
           id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL
       )""",
    """CREATE TABLE object_variants(
           id INTEGER PRIMARY KEY, object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
           variant TEXT NOT NULL, UNIQUE(object_id, variant)
       )""",
    """CREATE TABLE mentions(
           id INTEGER PRIMARY KEY,
           article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
           object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
           field TEXT NOT NULL CHECK(field IN ('title', 'lead', 'text')),
           start_offset INTEGER NOT NULL CHECK(start_offset >= 0),
           matched_text TEXT NOT NULL, context TEXT NOT NULL,
           UNIQUE(article_id, object_id, field, start_offset)
       )""",
    "CREATE INDEX mentions_object_article ON mentions(object_id, article_id)",
)


def migrate(db: sqlite3.Connection) -> bool:
    """Apply schema changes and indicate whether the catalogue needs its first backfill."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return False
    if version not in (0, 1, 2, 3):
        raise ValueError(f"Неподдерживаемая версия схемы SQLite: {version}")
    if version == 0:
        _create_catalogue(db)

    if version < 2:
        paths = tuple(f"$.{name}" for name in LEGACY_SENTIMENT_FIELDS)
        db.execute("""
            UPDATE articles SET payload=json_remove(payload, ?, ?, ?)
            WHERE coalesce(json_type(payload, ?), json_type(payload, ?), json_type(payload, ?)) IS NOT NULL
        """, paths + paths)
    db.execute("""
        CREATE TABLE IF NOT EXISTS sentiment_predictions (
            article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
            object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
            model TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            input_hash TEXT NOT NULL,
            sentiment TEXT CHECK(sentiment IN ('positive', 'neutral', 'negative')),
            assessment_target TEXT,
            target_scope TEXT CHECK(target_scope IN ('utmn', 'other', 'none', 'unclear')),
            evidence TEXT,
            status TEXT NOT NULL CHECK(status IN ('predicted', 'needs_review')),
            review_reason TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY(article_id, object_id, model, prompt_version)
        )
    """)
    if "article_revision" not in {row[1] for row in db.execute("PRAGMA table_info(sentiment_predictions)")}:
        db.execute("ALTER TABLE sentiment_predictions ADD COLUMN article_revision TEXT")
    # Legacy predictions are attributable to this revision only if the article has not been rewritten since.
    for rowid, title, lead, text in db.execute("""
        SELECT p.rowid, a.title, a.lead, a.text FROM sentiment_predictions p
        JOIN articles a ON a.id=p.article_id
        WHERE p.article_revision IS NULL AND julianday(p.created_at) >= julianday(a.updated_at)
    """).fetchall():
        db.execute("UPDATE sentiment_predictions SET article_revision=? WHERE rowid=?",
                   (article_revision(title, lead, text), rowid))
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return version == 0


def _create_catalogue(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE sources(
            id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'media', url TEXT,
            active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0, 1)),
            monitoring_method TEXT
        )
    """)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='articles'").fetchone():
        db.execute("""
            INSERT INTO sources(id, name)
            SELECT source, min(source_name) FROM articles GROUP BY source
        """)
        # Preserve any explicitly defined indexes or triggers on the existing table.
        definitions = db.execute("""
            SELECT sql FROM sqlite_master WHERE tbl_name='articles'
                AND type IN ('index', 'trigger') AND sql IS NOT NULL
            ORDER BY type, name
        """).fetchall()
        db.execute(ARTICLES.format(table="articles_migrated"))
        db.execute(f"""
            INSERT INTO articles_migrated ({ARTICLE_COLUMNS})
            SELECT {ARTICLE_COLUMNS} FROM articles
        """)
        counts = db.execute("""
            SELECT (SELECT count(*) FROM articles), (SELECT count(*) FROM articles_migrated)
        """).fetchone()
        if counts[0] != counts[1]:
            raise RuntimeError("При миграции SQLite изменилось число публикаций")
        if db.execute(f"""
            SELECT {ARTICLE_COLUMNS} FROM articles
            EXCEPT SELECT {ARTICLE_COLUMNS} FROM articles_migrated
        """).fetchone():
            raise RuntimeError("При миграции SQLite изменились данные публикаций")
        db.execute("DROP TABLE articles")
        db.execute("ALTER TABLE articles_migrated RENAME TO articles")
        for definition in definitions:
            db.execute(definition[0])
    else:
        db.execute(ARTICLES.format(table="articles"))

    for statement in SCHEMA:
        db.execute(statement)
    db.execute("INSERT INTO objects(id, name, role) VALUES (?, ?, ?)", (UTMN_ID, UTMN_NAME, "university"))
    db.executemany("INSERT INTO object_variants(object_id, variant) VALUES (?, ?)",
                   ((UTMN_ID, variant) for variant in UTMN_VARIANTS))


def sync_sources(db: sqlite3.Connection, sources: dict) -> None:
    db.executemany("""
        INSERT INTO sources(id, name, url, active, monitoring_method) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET name=excluded.name, url=excluded.url,
            active=excluded.active, monitoring_method=excluded.monitoring_method
        WHERE sources.name IS NOT excluded.name OR sources.url IS NOT excluded.url
            OR sources.active IS NOT excluded.active OR sources.monitoring_method IS NOT excluded.monitoring_method
    """, ((sid, src["name"], src["base_url"], src.get("enabled", False),
           src.get("discovery", {}).get("method")) for sid, src in sources.items()))
