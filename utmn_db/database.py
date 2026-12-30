"""SQLite storage for publications, topics and mentions."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from utmn_nlp.relevance import RelevanceMatcher

from .migrations import ARTICLE_COLUMNS, UTMN_ID, migrate, sync_sources
from .records import Article


def variant_matcher(variants):
    return RelevanceMatcher({}, {"variants": list(variants)})


def custom_variants(db):
    variants = {}
    for key, name, alias in db.execute("""
        SELECT o.id, o.name, v.variant FROM objects o
        LEFT JOIN object_variants v ON v.object_id=o.id
        WHERE o.id<>? ORDER BY o.id, v.id
    """, (UTMN_ID,)):
        names = variants.setdefault(key, [name])
        if alias and alias != name:
            names.append(alias)
    return variants


class Database:
    def __init__(self, path: Path, sources: dict, keywords: dict):
        self.path = Path(path)
        self.keywords = keywords
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A match for a subdivision or a person alone does not identify a mention of the university.
        direct_groups = [group for group in keywords.get('groups', [])
                         if group['id'] in {'abbr', 'full_name', 'gos_name'}]
        self.mention_matcher = RelevanceMatcher(dict(keywords, groups=direct_groups))
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            version = db.execute("PRAGMA user_version").fetchone()[0]
            migrated = migrate(db)
            sync_sources(db, sources)
            if migrated:
                for article in db.execute('SELECT id, title, subtitle, lead, text FROM articles'):
                    self.replace_mentions(db, article, UTMN_ID, self.mention_matcher)
            elif version < 18:
                matchers = self._mention_matchers(db)
                for article in db.execute("SELECT id, title, subtitle, lead, text FROM articles WHERE subtitle <> ''"):
                    for key, matcher in matchers.items():
                        self._add_mentions(db, article, key, matcher, subtitle_only=True)
            if version < 18:
                if db.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeError('После миграции SQLite нарушена ссылочная целостность')

    def collection_matcher(self):
        """Take one catalogue snapshot per pass, including in a long-lived worker."""
        with self.connect() as db:
            return RelevanceMatcher(self.keywords, custom_variants(db))

    def _mention_matchers(self, db):
        return {UTMN_ID: self.mention_matcher,
                **{key: variant_matcher(names) for key, names in custom_variants(db).items()}}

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

    def iter_records(self):
        with self.connect() as db:
            db.execute('BEGIN')
            candidates = defaultdict(list)
            scores = defaultdict(dict)
            for article_id, topic, position, score in db.execute("""
                SELECT article_id, topic, position, score FROM article_topics ORDER BY article_id, position, topic
            """):
                if position is not None:
                    candidates[article_id].append(topic)
                if score is not None:
                    scores[article_id][topic] = score
            columns = ", ".join(f"a.{column}" for column in ARTICLE_COLUMNS)
            for row in db.execute(f"""
                SELECT {columns}, s.name AS source_name
                FROM articles a JOIN sources s ON s.id=a.source
            """):
                record = dict(row)
                record['topic_candidates'] = candidates[row['id']]
                record['topic_candidates_scores'] = scores[row['id']]
                yield record

    @staticmethod
    def _sync_topics(db, article):
        article_id = article['id']
        positions = {topic: rank for rank, topic in enumerate(article['topic_candidates'], 1)}
        scores = article['topic_candidates_scores']
        updated = {(topic, positions.get(topic), scores.get(topic)) for topic in positions.keys() | scores.keys()}
        current = {tuple(row) for row in db.execute(
            'SELECT topic, position, score FROM article_topics WHERE article_id=?', (article_id,))}
        if current == updated:
            return
        db.execute('DELETE FROM article_topics WHERE article_id=?', (article_id,))
        db.executemany('INSERT INTO article_topics(article_id, topic, position, score) VALUES (?, ?, ?, ?)',
                       ((article_id, *topic) for topic in updated))

    @staticmethod
    def replace_mentions(db, article, object_id, matcher):
        db.execute('DELETE FROM mentions WHERE article_id=? AND object_id=?', (article['id'], object_id))
        Database._add_mentions(db, article, object_id, matcher)

    @staticmethod
    def _add_mentions(db, article, object_id, matcher, *, subtitle_only=False):
        title, subtitle, lead, text = (article[k] for k in ('title', 'subtitle', 'lead', 'text'))
        fields = [] if subtitle_only else [('title', title), ('text', text)]
        if not subtitle_only and lead and lead != title and lead not in text:
            fields.append(('lead', lead))
        if subtitle and subtitle not in (title, lead) and subtitle not in text:
            fields.append(('subtitle', subtitle))
        mentions = []
        for field, value in fields:
            spans = matcher.match(None, None, value).text_spans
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
                mentions.append((article['id'], object_id, field, start,
                                 value[left:right].strip()))
        if mentions:
            role = None
            if subtitle_only:
                role = db.execute('SELECT max(object_main_role) FROM mentions WHERE article_id=? AND object_id=?',
                                  (article['id'], object_id)).fetchone()[0]
            db.executemany('''
                INSERT INTO mentions(article_id, object_id, field, start_offset, context, object_main_role)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', ((*mention, role) for mention in mentions))

    def upsert(self, records):
        # Validate the whole batch before opening a write transaction.
        records = [Article.model_validate(r).model_dump(mode='json') for r in records]
        assignments = ','.join(f'{key}=excluded.{key}' for key in ARTICLE_COLUMNS[1:])
        differences = ' OR '.join(f'articles.{key} IS NOT excluded.{key}' for key in ARTICLE_COLUMNS[1:])
        placeholders = ','.join('?' for _ in ARTICLE_COLUMNS)
        statement = (f"INSERT INTO articles ({','.join(ARTICLE_COLUMNS)}) VALUES ({placeholders}) "
                     f'ON CONFLICT(id) DO UPDATE SET {assignments} WHERE {differences}')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            matchers = self._mention_matchers(db)
            sources = {r['source']: r['source_name'] for r in records if r['source_name']}
            for r in records:
                sources.setdefault(r['source'], r['source'])
            db.executemany('INSERT INTO sources(id, name) VALUES (?, ?) ON CONFLICT(id) DO NOTHING',
                           sources.items())
            for r in records:
                old = db.execute('''
                    SELECT title, subtitle, lead, text, sentiment FROM articles WHERE id=?
                ''', (r['id'],)).fetchone()
                content_changed = old is None or any(old[field] != r[field] for field in ('title', 'subtitle', 'lead', 'text'))
                # Legacy JSONL and raw records may contain object-specific scores.
                if content_changed:
                    r['sentiment'] = None
                else:
                    r['sentiment'] = old['sentiment']
                db.execute(statement, [r[key] for key in ARTICLE_COLUMNS])
                self._sync_topics(db, r)
                if content_changed:
                    for object_id, matcher in matchers.items():
                        self.replace_mentions(db, r, object_id, matcher)
        return len(records)

    def import_jsonl(self, path):
        path = Path(path)
        if not path.exists():
            return 0
        with path.open(encoding='utf-8') as f:
            return self.upsert(json.loads(line) for line in f if line.strip())
