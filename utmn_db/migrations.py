"""SQLite schema and the first migration of the monitoring catalogue."""
from __future__ import annotations

import sqlite3

from .records import LEGACY_SENTIMENT_FIELDS, RETIRED_ARTICLE_FIELDS, RETIRED_ARTICLE_METADATA


SCHEMA_VERSION = 18
UTMN_ID = "utmn"
UTMN_NAME = "Тюменский государственный университет"
UTMN_VARIANTS = ("ТюмГУ", UTMN_NAME, "Тюменский госуниверситет", "UTMN", "utmn.ru")
LEGACY_ARTICLE_COLUMNS = (
    "id, url, source, source_name, title, lead, text, published_at, "
    "collected_at, text_hash, sentiment, payload"
)
ARTICLE_COLUMNS = (
    "id", "url", "source", "title", "lead", "text", "published_at",
    "collected_at", "text_hash", "sentiment", "subtitle", "dup_group",
)
PUBLISHED_DATE_SQL = "julianday(published_at)"
ARTICLE_DATE_INDEXES = {
    "articles_date": f"{PUBLISHED_DATE_SQL} DESC, id",
    "articles_source_date": f"source, {PUBLISHED_DATE_SQL} DESC",
}

ARTICLES = """
    CREATE TABLE {table} (
        id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE,
        source TEXT NOT NULL REFERENCES sources(id), source_name TEXT NOT NULL,
        title TEXT NOT NULL, lead TEXT NOT NULL, text TEXT NOT NULL,
        published_at TEXT NOT NULL,
        collected_at TEXT NOT NULL, text_hash TEXT NOT NULL,
        sentiment TEXT, payload TEXT NOT NULL
    )
"""


MENTIONS = """CREATE TABLE mentions(
    id INTEGER PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    object_id TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    field TEXT NOT NULL CHECK(field IN ('title', 'subtitle', 'lead', 'text')),
    start_offset INTEGER NOT NULL CHECK(start_offset >= 0),
    context TEXT NOT NULL,
    object_main_role TEXT CHECK(object_main_role IN ('да', 'нет')),
    UNIQUE(article_id, object_id, field, start_offset)
)"""
MENTIONS_INDEX = "CREATE INDEX mentions_object_article ON mentions(object_id, article_id)"

SCHEMA = (
    "CREATE INDEX IF NOT EXISTS articles_hash ON articles(text_hash)",
    """CREATE TABLE IF NOT EXISTS checkpoints(
           source TEXT PRIMARY KEY, last_successful_date TEXT NOT NULL
       )""",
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
    MENTIONS,
    MENTIONS_INDEX,
)


def migrate(db: sqlite3.Connection) -> bool:
    """Apply schema changes and indicate whether the catalogue needs its first backfill."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return False
    if not 0 <= version < SCHEMA_VERSION:
        raise ValueError(f"Неподдерживаемая версия схемы SQLite: {version}")
    if version < 9:
        for index in ARTICLE_DATE_INDEXES:
            db.execute(f"DROP INDEX IF EXISTS {index}")
    if version == 0:
        _create_catalogue(db)

    if version < 2:
        paths = tuple(f"$.{name}" for name in LEGACY_SENTIMENT_FIELDS)
        db.execute("""
            UPDATE articles SET payload=json_remove(payload, ?, ?, ?)
            WHERE coalesce(json_type(payload, ?), json_type(payload, ?), json_type(payload, ?)) IS NOT NULL
        """, paths + paths)
    if "day" in {row[1] for row in db.execute("PRAGMA table_info(checkpoints)")}:
        db.execute("ALTER TABLE checkpoints RENAME COLUMN day TO last_successful_date")
    if "matched_text" in {row[1] for row in db.execute("PRAGMA table_info(mentions)")}:
        db.execute("ALTER TABLE mentions DROP COLUMN matched_text")
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sentiment_predictions'").fetchone():
        _move_sentiments(db)
    if version < 9:
        _drop_retired_article_fields(db)
        for index, columns in ARTICLE_DATE_INDEXES.items():
            db.execute(f"CREATE INDEX {index} ON articles({columns})")
    if "object_main_role" not in {row[1] for row in db.execute("PRAGMA table_info(mentions)")}:
        db.execute("ALTER TABLE mentions ADD COLUMN object_main_role TEXT CHECK(object_main_role IN ('да', 'нет'))")
    if version < 11:
        _move_article_payload(db)
    columns = {row[1] for row in db.execute("PRAGMA table_info(articles)")}
    for field in ("source_name", *RETIRED_ARTICLE_METADATA):
        if field in columns:
            db.execute(f"ALTER TABLE articles DROP COLUMN {field}")
    if version < 14:
        db.execute("DROP TABLE IF EXISTS worker_state")
    if version < 15:
        db.execute("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user','admin')),
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                password_hash TEXT NOT NULL,
                session_hash TEXT UNIQUE,
                session_expires INTEGER,
                last_login INTEGER,
                CHECK((session_hash IS NULL) = (session_expires IS NULL))
            )
        """)
    if version < 16:
        db.execute("""
            CREATE TABLE reports (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                object_id TEXT REFERENCES objects(id),
                title TEXT NOT NULL,
                date_from TEXT NOT NULL,
                date_to TEXT NOT NULL CHECK(date_to >= date_from),
                created_at TEXT NOT NULL,
                parameters TEXT NOT NULL CHECK(json_valid(parameters)),
                summary TEXT NOT NULL CHECK(json_valid(summary))
            )
        """)
        db.execute("CREATE INDEX reports_owner ON reports(user_id, id DESC)")
        db.execute("CREATE INDEX reports_object ON reports(object_id)")
        db.execute("""
            CREATE TABLE report_articles (
                report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
                article_id TEXT NOT NULL REFERENCES articles(id),
                PRIMARY KEY(report_id, article_id)
            )
        """)
        db.execute("CREATE INDEX report_articles_article ON report_articles(article_id)")
    if version < 17:
        db.execute("""
            CREATE TABLE report_objects (
                report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
                object_id TEXT NOT NULL REFERENCES objects(id),
                PRIMARY KEY(report_id, object_id)
            )
        """)
        db.execute("""
            INSERT INTO report_objects(report_id, object_id)
            SELECT id, object_id FROM reports WHERE object_id IS NOT NULL
        """)
        db.execute("DROP INDEX reports_object")
        db.execute("ALTER TABLE reports DROP COLUMN object_id")
        db.execute("CREATE INDEX report_objects_object ON report_objects(object_id)")
        # Older scores describe the university. Queue them for article-level analysis.
        db.execute("UPDATE articles SET sentiment=NULL WHERE sentiment IS NOT NULL")
    if 0 < version < 18:
        # SQLite requires a table rebuild to extend the field CHECK constraint.
        db.execute("ALTER TABLE mentions RENAME TO mentions_before_subtitle")
        db.execute(MENTIONS)
        db.execute("""
            INSERT INTO mentions(id, article_id, object_id, field, start_offset, context, object_main_role)
            SELECT id, article_id, object_id, field, start_offset, context, object_main_role
            FROM mentions_before_subtitle
        """)
        db.execute("DROP TABLE mentions_before_subtitle")
        db.execute(MENTIONS_INDEX)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return version == 0


def _drop_retired_article_fields(db: sqlite3.Connection) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(articles)")}
    for field in RETIRED_ARTICLE_FIELDS:
        if field in columns:
            db.execute(f"ALTER TABLE articles DROP COLUMN {field}")
    paths = tuple(f"$.{field}" for field in RETIRED_ARTICLE_FIELDS)
    placeholders = ", ".join("?" for _ in paths)
    present = " OR ".join("json_type(payload, ?) IS NOT NULL" for _ in paths)
    db.execute(f"UPDATE articles SET payload=json_remove(payload, {placeholders}) WHERE {present}", paths + paths)


def _move_sentiments(db: sqlite3.Connection) -> None:
    db.execute("""
        WITH latest AS (
            SELECT article_id, sentiment, row_number() OVER (
                PARTITION BY article_id ORDER BY created_at DESC, rowid DESC
            ) AS position
            FROM sentiment_predictions WHERE object_id=?
        )
        UPDATE articles
        SET sentiment=latest.sentiment, payload=json_set(articles.payload, '$.sentiment', latest.sentiment)
        FROM latest
        WHERE articles.id=latest.article_id AND latest.position=1 AND articles.sentiment IS NULL
          AND latest.sentiment IN ('positive', 'neutral', 'negative')
    """, (UTMN_ID,))
    db.execute("DROP TABLE sentiment_predictions")


def _move_article_payload(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE article_topics (
            article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
            topic TEXT NOT NULL,
            position INTEGER CHECK(position >= 1),
            score REAL,
            PRIMARY KEY(article_id, topic),
            UNIQUE(article_id, position),
            CHECK(position IS NOT NULL OR score IS NOT NULL)
        )
    """)
    db.execute("CREATE INDEX article_topics_candidates ON article_topics(topic, article_id) WHERE position IS NOT NULL")
    db.execute("ALTER TABLE articles ADD COLUMN subtitle TEXT")
    db.execute("ALTER TABLE articles ADD COLUMN dup_group TEXT NOT NULL DEFAULT ''")
    db.execute("""
        UPDATE articles SET
            subtitle=json_extract(payload, '$.subtitle'),
            dup_group=coalesce(json_extract(payload, '$.dup_group'), id)
    """)
    db.execute("""
        INSERT INTO article_topics(article_id, topic, position, score)
        SELECT a.id, candidate.value, candidate.key + 1,
               (SELECT score.value FROM json_each(a.payload, '$.topic_candidates_scores') AS score
                WHERE score.key=candidate.value)
        FROM articles a, json_each(a.payload, '$.topic_candidates') AS candidate
        UNION ALL
        SELECT a.id, score.key, NULL, score.value
        FROM articles a, json_each(a.payload, '$.topic_candidates_scores') AS score
        WHERE NOT EXISTS (
            SELECT 1 FROM json_each(a.payload, '$.topic_candidates') AS candidate
            WHERE candidate.value=score.key
        )
    """)
    db.execute("ALTER TABLE articles DROP COLUMN payload")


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
            INSERT INTO articles_migrated ({LEGACY_ARTICLE_COLUMNS})
            SELECT {LEGACY_ARTICLE_COLUMNS} FROM articles
        """)
        counts = db.execute("""
            SELECT (SELECT count(*) FROM articles), (SELECT count(*) FROM articles_migrated)
        """).fetchone()
        if counts[0] != counts[1]:
            raise RuntimeError("При миграции SQLite изменилось число публикаций")
        if db.execute(f"""
            SELECT {LEGACY_ARTICLE_COLUMNS} FROM articles
            EXCEPT SELECT {LEGACY_ARTICLE_COLUMNS} FROM articles_migrated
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
