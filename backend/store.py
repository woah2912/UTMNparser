"""SQLite access for the dashboard."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


def article_revision(title, lead, text):
    payload = json.dumps([title, lead, text], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


PREDICTION_FIELDS = ('status', 'sentiment', 'evidence', 'assessment_target', 'review_reason', 'prompt_version')
REVIEW_STATE = """CASE WHEN a.sentiment IS NOT NULL THEN 'confirmed'
                     ELSE coalesce(p.status, 'pending') END"""
UNIVERSITY = 'utmn'


class UnknownObject(ValueError):
    pass


class DuplicateObject(ValueError):
    pass


def _object_matches(names):
    phrases = [r'\s+'.join(map(re.escape, name.split())) for name in names]
    pattern = re.compile(r'(?<!\w)(?:' + '|'.join(phrases) + r')(?!\w)', re.IGNORECASE)
    return lambda title, lead, text: any(pattern.search(field) for field in (title, lead, text))


def _forecast_join(db):
    columns = {row['name'] for row in db.execute('PRAGMA table_info(sentiment_predictions)')}
    if not columns:
        return ''
    current = ("p2.article_revision=article_revision(a.title,a.lead,a.text)" if 'article_revision' in columns
               else "julianday(p2.created_at)>=julianday(a.updated_at)")
    return f"""
        LEFT JOIN sentiment_predictions p ON p.rowid=(
            SELECT p2.rowid FROM sentiment_predictions p2
            WHERE p2.article_id=a.id AND p2.object_id='utmn' AND {current}
            ORDER BY p2.created_at DESC, p2.model, p2.prompt_version DESC LIMIT 1
        )
    """


def _projection(join):
    state = REVIEW_STATE if join else "CASE WHEN a.sentiment IS NULL THEN 'pending' ELSE 'confirmed' END"
    fields = ','.join(f'p.{key} AS prediction_{key}' if join else f'NULL AS prediction_{key}'
                      for key in PREDICTION_FIELDS)
    return state, f'a.*, {state} AS review_state, {fields}'


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.create_function('casefold', 1, lambda s: (s or '').casefold())
        db.create_function('article_revision', 3, article_revision, deterministic=True)
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            yield db

    @staticmethod
    def _object(db, object_id):
        obj = db.execute('SELECT id,name,role FROM objects WHERE id=?', (object_id,)).fetchone()
        if obj is None:
            raise UnknownObject(object_id)
        variants = [row['variant'] for row in db.execute(
            'SELECT variant FROM object_variants WHERE object_id=? ORDER BY id', (object_id,))]
        return dict(obj, variants=variants)

    def list_objects(self):
        with self.connect() as db:
            db.execute('BEGIN')
            rows = db.execute('SELECT id FROM objects ORDER BY id != ?, casefold(name), id', (UNIVERSITY,))
            return [self._object(db, row['id']) for row in rows]

    def save_object(self, name, role, variants, object_id=None):
        new_id = uuid4().hex if object_id is None else object_id
        with self.write() as db:
            if object_id is not None:
                self._object(db, object_id)
            if any(row['name'].casefold() == name.casefold() for row in db.execute(
               'SELECT name FROM objects WHERE id != ?', (new_id,))):
                raise DuplicateObject(name)
            db.execute('''INSERT INTO objects(id,name,role) VALUES(?,?,?)
                          ON CONFLICT(id) DO UPDATE SET name=excluded.name, role=excluded.role''',
                       (new_id, name, role))
            db.execute('DELETE FROM object_variants WHERE object_id=?', (new_id,))
            db.executemany('INSERT INTO object_variants(object_id,variant) VALUES(?,?)',
                           [(new_id, variant) for variant in variants])
            return self._object(db, new_id)

    @staticmethod
    def decode(row, custom_object=False):
        record = json.loads(row['payload'])
        for field in ('sentiment_candidate', 'sentiment_candidate_score', 'sentiment_candidate_hits'):
            record.pop(field, None)
        record.update(sentiment=row['sentiment'], topic=json.loads(row['topic']) if row['topic'] else None,
                      topic_primary=row['topic_primary'])
        record['review_state'] = row['review_state']
        record['sentiment_prediction'] = ({key: row[f'prediction_{key}'] for key in PREDICTION_FIELDS}
                                          if row['prediction_status'] else None)
        if custom_object:
            record.update(sentiment=None, sentiment_prediction=None, review_state='pending')
        return record

    def search(self, query='', source='', page=1, page_size=25, *, review='', sentiment='',
               published_from=None, published_before=None, object_id='', sources=()):
        clauses, args = [], []
        if query:
            clauses.append("""(casefold(a.title) LIKE ? ESCAPE '\\'
                            OR casefold(a.lead) LIKE ? ESCAPE '\\' OR casefold(a.text) LIKE ? ESCAPE '\\')""")
            q = query.casefold().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            args.extend([f'%{q}%'] * 3)
        if source:
            clauses.append('a.source=?')
            args.append(source)
        if sources:
            clauses.append('a.source IN (SELECT value FROM json_each(?))')
            args.append(json.dumps(sources))
        if published_from is not None:
            clauses.append('a.published_ts>=?')
            args.append(published_from)
        if published_before is not None:
            clauses.append('a.published_ts<?')
            args.append(published_before)
        with self.connect() as db:
            db.execute('BEGIN')
            custom_object = object_id not in ('', UNIVERSITY)
            obj = self._object(db, object_id) if object_id else None
            if custom_object:
                db.create_function('staff_mentions', 3, _object_matches([obj['name'], *obj['variants']]),
                                   deterministic=True)
                clauses.append('staff_mentions(a.title,a.lead,a.text)')
            elif obj:
                clauses.append('EXISTS (SELECT 1 FROM mentions m WHERE m.object_id=? AND m.article_id=a.id)')
                args.append(UNIVERSITY)

            join = '' if custom_object else _forecast_join(db)
            state, fields = _projection(join)
            if review:
                if custom_object:
                    state = "'pending'"
                clauses.append(f'({state})=?')
                args.append(review)
            if sentiment:
                tone = 'coalesce(a.sentiment,p.sentiment)' if join else 'a.sentiment'
                clauses.append('NULL=?' if custom_object else f'{tone}=?')
                args.append(sentiment)
            where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
            count_join = join if review or sentiment else ''
            count = db.execute('SELECT count(*) FROM articles a ' + count_join + where, args).fetchone()[0]
            query_sql = f'SELECT {fields} FROM articles a ' + join + where + ' ORDER BY a.published_ts DESC,a.id'
            if page_size is not None:
                query_sql += ' LIMIT ? OFFSET ?'
                args = args + [page_size, (page-1)*page_size]
            rows = db.execute(query_sql, args)
            result = dict(total=count, page=page, page_size=page_size,
                          items=[self.decode(row, custom_object) for row in rows])
            if obj:
                result['object'] = obj
            return result

    def get(self, article_id, object_id=''):
        with self.connect() as db:
            db.execute('BEGIN')
            custom_object = object_id not in ('', UNIVERSITY)
            if object_id:
                self._object(db, object_id)
            join = '' if custom_object else _forecast_join(db)
            _, fields = _projection(join)
            row = db.execute(f'SELECT {fields} FROM articles a ' + join + ' WHERE a.id=?', (article_id,)).fetchone()
            if row:
                result = self.decode(row, custom_object)
                result['revision'] = article_revision(row['title'], row['lead'], row['text'])
                return result
            return None

    def set_sentiment(self, article_id, label, revision, previous):
        with self.write() as db:
            row = db.execute('SELECT title,lead,text,sentiment FROM articles WHERE id=?', (article_id,)).fetchone()
            if row is None:
                return 'missing'
            title, lead, text, stored = row
            if article_revision(title, lead, text) != revision or (stored != previous and stored != label):
                return 'changed'
            if stored != label:
                db.execute("UPDATE articles SET sentiment=?, payload=json_set(payload,'$.sentiment',?) WHERE id=?",
                           (label, label, article_id))
            return 'saved'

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
