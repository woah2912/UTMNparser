"""SQLite storage; scalar columns for queries, complete JSON for lossless export."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from utmn_nlp.relevance import RelevanceMatcher

from .migrations import UTMN_ID, migrate, sync_sources
from .records import Article


class Database:
    def __init__(self, path: Path, sources: dict, keywords: dict):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A match for a subdivision or a person alone does not identify a mention of the university.
        direct_groups = [group for group in keywords.get('groups', [])
                         if group['id'] in {'abbr', 'full_name', 'gos_name'}]
        self.mention_matcher = RelevanceMatcher(dict(keywords, groups=direct_groups))
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            migrated = migrate(db)
            sync_sources(db, sources)
            if migrated:
                for article in db.execute('SELECT id, title, lead, text FROM articles'):
                    self._replace_mentions(db, article)
                if db.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeError('После миграции SQLite нарушена ссылочная целостность')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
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

    def iter_records(self):
        with self.connect() as db:
            for row in db.execute('SELECT payload,sentiment,topic,topic_primary FROM articles'):
                yield self.decode(row)

    def _replace_mentions(self, db, article):
        db.execute('DELETE FROM mentions WHERE article_id=? AND object_id=?', (article['id'], UTMN_ID))
        title, lead, text = article['title'], article['lead'], article['text']
        fields = [('title', title), ('text', text)]
        if lead and lead != title and lead not in text:
            fields.append(('lead', lead))
        mentions = []
        for field, value in fields:
            spans = self.mention_matcher.match(None, None, value).text_spans
            previous_end = 0
            # Prefer the longer alias when both UTMN and utmn.ru match one position.
            for start, end in sorted(spans, key=lambda span: (span[0], -span[1])):
                if start < previous_end:
                    continue
                previous_end = end
                left = value.rfind('\n', 0, start) + 1
                right = value.find('\n', end)
                if right == -1:
                    right = len(value)
                mentions.append((article['id'], UTMN_ID, field, start,
                                 value[start:end], value[left:right].strip()))
        db.executemany('''
            INSERT INTO mentions(article_id, object_id, field, start_offset, matched_text, context)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', mentions)

    def upsert(self, records):
        # Validate the whole batch before opening a write transaction.
        records = [Article.model_validate(r).model_dump(mode='json') for r in records]
        columns = ('id', 'url', 'source', 'source_name', 'title', 'lead', 'text', 'published_at',
                   'collected_at', 'author', 'text_hash', 'sentiment', 'topic', 'topic_primary')
        write_columns = (*columns, 'published_ts', 'payload', 'updated_at')
        assignments = ','.join(f'{key}=excluded.{key}' for key in write_columns[1:])
        differences = ' OR '.join(f'articles.{key} IS NOT excluded.{key}' for key in write_columns[1:-1])
        placeholders = ','.join('?' for _ in write_columns)
        statement = (f"INSERT INTO articles ({','.join(write_columns)}) VALUES ({placeholders}) "
                     f'ON CONFLICT(id) DO UPDATE SET {assignments} WHERE {differences}')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            updated_at = dt.datetime.now(dt.timezone.utc).isoformat()
            sources = {r['source']: r['source_name'] for r in records}
            db.executemany('INSERT INTO sources(id, name) VALUES (?, ?) ON CONFLICT(id) DO NOTHING',
                           sources.items())
            for r in records:
                old = db.execute('''
                    SELECT title, lead, text, sentiment, topic, topic_primary FROM articles WHERE id=?
                ''', (r['id'],)).fetchone()
                if old:
                    for key in ('sentiment', 'topic', 'topic_primary'):
                        if old[key] is not None:
                            r[key] = json.loads(old[key]) if key == 'topic' else old[key]
                values = [json.dumps(r[k], ensure_ascii=False) if k == 'topic' and r[k] is not None else r[k]
                          for k in columns]
                values += [dt.datetime.fromisoformat(r['published_at']).timestamp(),
                           json.dumps(r, ensure_ascii=False), updated_at]
                db.execute(statement, values)
                if old is None or any(old[field] != r[field] for field in ('title', 'lead', 'text')):
                    self._replace_mentions(db, r)
        return len(records)

    def import_jsonl(self, path):
        path = Path(path)
        if not path.exists():
            return 0
        with path.open(encoding='utf-8') as f:
            return self.upsert(json.loads(line) for line in f if line.strip())
