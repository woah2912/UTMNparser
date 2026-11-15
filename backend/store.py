"""SQLite reader. Requires only Python's standard library and the database file."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.create_function('casefold', 1, lambda s: (s or '').casefold())
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        record = json.loads(row['payload'])
        record.update(sentiment=row['sentiment'], topic=json.loads(row['topic']) if row['topic'] else None,
                      topic_primary=row['topic_primary'])
        return record

    def search(self, query='', source='', page=1, page_size=25):
        clauses, args = [], []
        if query:
            clauses.append("(casefold(title) LIKE ? ESCAPE '\\' OR casefold(text) LIKE ? ESCAPE '\\')")
            q = query.casefold().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            args += [f'%{q}%', f'%{q}%']
        if source:
            clauses.append('source=?')
            args.append(source)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.connect() as db:
            count = db.execute('SELECT count(*) FROM articles' + where, args).fetchone()[0]
            rows = db.execute('SELECT * FROM articles' + where + ' ORDER BY published_ts DESC,id LIMIT ? OFFSET ?',
                              args + [page_size, (page-1)*page_size]).fetchall()
            return dict(total=count, page=page, page_size=page_size, items=[self.decode(r) for r in rows])

    def get(self, article_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM articles WHERE id=?', (article_id,)).fetchone()
            return self.decode(row) if row else None

    def status(self):
        with self.connect() as db:
            sources = [dict(r) for r in db.execute('SELECT source,source_name,count(*) AS count FROM articles GROUP BY source ORDER BY count DESC')]
            runs = [dict(r) for r in db.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 10')]
            for r in runs:
                r['details'] = json.loads(r['details'])
            scheduler = {'enabled': False, 'running': False}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_state'").fetchone():
                row = db.execute('SELECT payload FROM worker_state WHERE id=1').fetchone()
                if row:
                    scheduler = json.loads(row['payload'])
            return dict(total=sum(r['count'] for r in sources), sources=sources, runs=runs, scheduler=scheduler)
