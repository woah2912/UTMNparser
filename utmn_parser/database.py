"""SQLite storage; scalar columns for queries, complete JSON for lossless export."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .config import ROOT
from .schema import Article


def database_path(cfg):
    path = Path(cfg.settings.get('database', {}).get('path', 'data/monitoring.sqlite3'))
    return path if path.is_absolute() else ROOT / path


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS articles (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL, source_name TEXT NOT NULL,
                    title TEXT NOT NULL, lead TEXT NOT NULL, text TEXT NOT NULL,
                    published_at TEXT NOT NULL, published_ts REAL NOT NULL,
                    collected_at TEXT NOT NULL, author TEXT, text_hash TEXT NOT NULL,
                    sentiment TEXT, topic TEXT, topic_primary TEXT,
                    payload TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS articles_date ON articles(published_ts DESC, id);
                CREATE INDEX IF NOT EXISTS articles_source_date ON articles(source, published_ts DESC);
                CREATE INDEX IF NOT EXISTS articles_hash ON articles(text_hash);
                CREATE TABLE IF NOT EXISTS checkpoints(source TEXT PRIMARY KEY, day TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS worker_state(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs(
                    id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
                    status TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}'
                );
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        record = json.loads(row['payload'])
        record.update(sentiment=row['sentiment'], topic=json.loads(row['topic']) if row['topic'] else None,
                      topic_primary=row['topic_primary'])
        return record

    def all_records(self):
        with self.connect() as db:
            return [self.decode(row) for row in db.execute('SELECT * FROM articles')]

    def upsert(self, records):
        # Validate the whole batch before opening a write transaction.
        records = [Article.model_validate(r).model_dump(mode='json') for r in records]
        with self.connect() as db:
            for r in records:
                old = db.execute('SELECT sentiment, topic, topic_primary FROM articles WHERE id=?', (r['id'],)).fetchone()
                if old:
                    for key in ('sentiment', 'topic', 'topic_primary'):
                        if old[key] is not None:
                            r[key] = json.loads(old[key]) if key == 'topic' else old[key]
                cols = ['id', 'url', 'source', 'source_name', 'title', 'lead', 'text', 'published_at',
                        'collected_at', 'author', 'text_hash', 'sentiment', 'topic', 'topic_primary']
                values = [json.dumps(r[k], ensure_ascii=False) if k == 'topic' and r[k] is not None else r[k] for k in cols]
                cols += ['published_ts', 'payload', 'updated_at']
                values += [dt.datetime.fromisoformat(r['published_at']).timestamp(),
                           json.dumps(r, ensure_ascii=False), dt.datetime.now(dt.timezone.utc).isoformat()]
                updates = ','.join(f'{k}=excluded.{k}' for k in cols if k != 'id')
                db.execute(f"INSERT INTO articles ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
                           f'ON CONFLICT(id) DO UPDATE SET {updates}', values)
        return len(records)

    def import_jsonl(self, path):
        path = Path(path)
        if not path.exists():
            return 0
        with path.open(encoding='utf-8') as f:
            records = [json.loads(line) for line in f if line.strip()]
        return self.upsert(records)

    def search(self, query='', source='', page=1, page_size=25):
        clauses, args = [], []
        if query:
            # Python casefold works with Cyrillic; SQLite's default lower() does not.
            clauses.append('(casefold(title) LIKE ? ESCAPE \'\\\' OR casefold(text) LIKE ? ESCAPE \'\\\')')
            q = query.casefold().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            args += [f'%{q}%', f'%{q}%']
        if source:
            clauses.append('source=?')
            args.append(source)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.connect() as db:
            db.create_function('casefold', 1, lambda s: (s or '').casefold())
            total = db.execute('SELECT count(*) FROM articles' + where, args).fetchone()[0]
            rows = db.execute('SELECT * FROM articles' + where + ' ORDER BY published_ts DESC, id LIMIT ? OFFSET ?',
                              args + [page_size, (page - 1) * page_size]).fetchall()
            return {'total': total, 'page': page, 'page_size': page_size, 'items': [self.decode(r) for r in rows]}

    def get(self, article_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM articles WHERE id=?', (article_id,)).fetchone()
            return self.decode(row) if row else None

    def status(self):
        with self.connect() as db:
            sources = [dict(r) for r in db.execute('SELECT source, source_name, count(*) AS count FROM articles GROUP BY source ORDER BY count DESC')]
            runs = [dict(r) for r in db.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 10')]
            for run in runs:
                run['details'] = json.loads(run['details'])
            return {'total': sum(s['count'] for s in sources), 'sources': sources, 'runs': runs}
