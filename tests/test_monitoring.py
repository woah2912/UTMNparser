import copy
import datetime as dt
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from utmn_parser.config import Config, Period
from utmn_parser.database import Database, database_path
from utmn_parser.locking import parser_lock
from utmn_parser.monitor import Scheduler, update
from utmn_parser.pipeline import build_dataset
from utmn_parser.report import build_report
from utmn_parser.schema import LEGACY_SENTIMENT_FIELDS
from utmn_parser.sentiment import EvidenceReview, Prediction, _review_reason, analyze_batch


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = Config()
        self.cfg.settings = copy.deepcopy(self.cfg.settings)
        self.cfg.settings['database'] = {'path': str(self.root / 'test.sqlite3')}
        for key in ('jsonl', 'state_dir', 'raw_dir', 'reports_dir', 'txt_dir'):
            self.cfg.settings['output'][key] = str(self.root / key)
        self.cfg.settings['output']['txt_export'] = False
        article_text = (
            'Учёные Тюменского государственного университета представили результаты нового исследования. '
            'На семинаре сотрудники ТюмГУ обсудили с участниками научные материалы и планы следующего проекта.'
        )
        published = '2026-11-09T12:00:00+05:00'
        self.record = {
            'id': 'ria-test-fixture', 'url': 'https://example.org/test-article',
            'source': 'ria', 'source_name': 'Тестовое СМИ', 'source_priority': 2,
            'title': 'Учёные ТюмГУ представили результаты исследования',
            'lead': article_text, 'text': article_text, 'text_len': len(article_text),
            'published_at': published, 'collected_at': published, 'is_ad': False,
            'matched_keywords': ['ТюмГУ'], 'matched_fragments': {'text': ['ТюмГУ']},
            'relevance_score': 5.0, 'mention_prominence': 'title', 'mention_count': 3,
            'topic_candidates': ['наука и исследования'], 'topic_candidates_scores': {},
            'sentiment': None, 'topic': None, 'topic_primary': None,
            'text_hash': 'a' * 40, 'dup_group': 'ria-test-fixture', 'dup_group_size': 1,
            'is_dup_canonical': True, 'similar_articles': [], 'parser_version': 'test',
        }
        self.db = Database(database_path(self.cfg), self.cfg)

    def test_migration_preserves_legacy_rows_and_rolls_back_on_failure(self):
        record = dict(self.record, source='archive', sentiment='negative', topic=['прочее'])
        self.db.upsert([record])
        with self.db.connect() as db:
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name='articles'").fetchone()[0]
            row = tuple(db.execute('SELECT * FROM articles').fetchone())
        legacy = self.root / 'legacy.sqlite3'
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute(sql.replace(' REFERENCES sources(id)', ''))
            placeholders = ','.join('?' for _ in row)
            db.execute(f'INSERT INTO articles VALUES ({placeholders})', row)

        with patch.object(Database, '_replace_mentions', side_effect=RuntimeError('test failure')):
            with self.assertRaisesRegex(RuntimeError, 'test failure'):
                Database(legacy, self.cfg)
        with closing(sqlite3.connect(legacy)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 0)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='sources'").fetchone())
            self.assertEqual(db.execute('SELECT * FROM articles').fetchone(), row)

        migrated = Database(legacy, self.cfg)
        self.assertEqual(migrated.get(record['id'])['sentiment'], 'negative')
        with migrated.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT * FROM articles').fetchone()), row)
            self.assertEqual(db.execute("SELECT active FROM sources WHERE id='archive'").fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM mentions').fetchone()[0], 3)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE articles SET source='missing'")
        with Database(legacy, self.cfg).connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mentions').fetchone()[0], 3)

    def test_mentions_follow_text_updates_and_keep_context(self):
        self.db.upsert([self.record])
        self.db.upsert([self.record])
        with self.db.connect() as db:
            fields = db.execute('SELECT field, matched_text, context FROM mentions ORDER BY id').fetchall()
            self.assertEqual([r['field'] for r in fields], ['title', 'text', 'text'])
            self.assertIn('Тюменского государственного университета', fields[1]['context'])
        updated_text = (
            'В ТюмГУ открылась новая лаборатория. Расписание открытых занятий и условия участия '
            'для школьников и студентов опубликованы на utmn.ru.'
        )
        self.db.upsert([dict(self.record, title='Открытие лаборатории', lead=updated_text,
                             text=updated_text, text_len=len(updated_text))])
        with self.db.connect() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT matched_text, context FROM mentions')],
                             [('ТюмГУ', updated_text), ('utmn.ru', updated_text)])

    def test_idempotent_import_and_annotation_preservation(self):
        self.db.upsert([self.record])
        with self.db.connect() as con:
            con.execute("UPDATE articles SET sentiment='negative',topic='[]',topic_primary='прочее'")
        updated = dict(self.record, title='Обновлённый заголовок')
        self.db.upsert([updated])
        self.assertEqual(self.db.status()['total'], 1)
        actual = self.db.get(updated['id'])
        self.assertEqual(actual['title'], updated['title'])
        self.assertEqual(actual['sentiment'], 'negative')
        self.assertEqual(actual['topic'], [])
        self.assertEqual(actual['matched_fragments'], updated['matched_fragments'])

    def test_old_exports_and_database_keep_final_sentiment_only(self):
        labels = dict(zip(LEGACY_SENTIMENT_FIELDS, ('positive', 1.0, {'positive': ['успех']})))
        old = dict(self.record, sentiment='negative', **labels)
        path = self.cfg.path('jsonl')
        path.write_text(json.dumps(old, ensure_ascii=False) + '\n', encoding='utf-8')
        self.assertEqual(self.db.import_jsonl(path), 1)
        actual = self.db.get(old['id'])
        self.assertFalse(actual.keys() & labels.keys())
        self.assertEqual(actual['sentiment'], 'negative')

        with self.db.connect() as db:
            legacy_payload = json.dumps(dict(actual, **labels), ensure_ascii=False)
            db.execute('UPDATE articles SET payload=? WHERE id=?', (legacy_payload, old['id']))
            db.execute('PRAGMA user_version=1')
        upgraded = Database(self.db.path, self.cfg)
        self.assertEqual(upgraded.get(old['id']), actual)

        day = dt.date.fromisoformat(old['published_at'][:10])
        report = build_report(self.cfg, Period(day, day), [old, dict(old, sentiment=None)], {}, {}, {})
        self.assertEqual(report['sentiment'], {'negative': 1})
        self.assertEqual(report['sentiment_labeled'], 1)

    def test_sentiment_batch_saves_separately_and_skips_identical_input(self):
        record = dict(self.record, sentiment='negative')
        self.db.upsert([record])
        content = json.dumps({
            'assessment_target': 'Тюменский государственный университет', 'target_scope': 'utmn',
            'sentiment': 'positive', 'evidence': record['title'], 'needs_review': False,
        })
        with patch('utmn_parser.sentiment.requests.Session') as factory:
            session = factory.return_value.__enter__.return_value
            session.get.return_value.json.return_value = {'data': [{'id': 'qwen3-8b-test'}]}
            session.post.return_value.json.side_effect = [
                {'choices': [{'finish_reason': 'length', 'message': {'content': '{"unfinished"'}}]},
                {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]},
                {'choices': [{'message': {'content': '{"supported":true,"reason":"Цитата подтверждает оценку."}'}}]},
            ]
            self.assertEqual(analyze_batch(self.db, 8081, [record['id']], 10), 0)
            self.assertEqual(analyze_batch(self.db, 8081, [record['id']], 10), 0)
            self.assertEqual([c.kwargs['json']['max_tokens'] for c in session.post.call_args_list],
                             [220, 480, 220])
            self.assertFalse(session.trust_env)
        with self.db.connect() as db:
            forecast = db.execute('SELECT article_id, sentiment, status FROM sentiment_predictions').fetchone()
            self.assertEqual(tuple(forecast), (record['id'], 'positive', 'predicted'))
        self.assertEqual(self.db.get(record['id'])['sentiment'], 'negative')

    def test_sentiment_review_flags_external_target_and_unverified_quote(self):
        prediction = Prediction(assessment_target='Перевозчик', target_scope='other', sentiment='negative',
                                evidence='Такой цитаты в статье нет.', needs_review=False)
        sections = ('Студенты пожаловались на маршрут до ТюмГУ.',)
        reason = _review_reason(prediction, sections, ('ТюмГУ',))
        self.assertIn('объект оценки', reason)
        self.assertIn('цитата не подтверждена', reason)
        neutral = prediction.model_copy(update={'sentiment': 'neutral', 'evidence': sections[0]})
        self.assertIsNone(_review_reason(neutral, sections, ('ТюмГУ',)))

    def test_sentiment_does_not_save_prediction_if_article_changes_during_request(self):
        self.db.upsert([self.record])
        prediction = Prediction(assessment_target='ТюмГУ', target_scope='utmn', sentiment='positive',
                                evidence=self.record['title'], needs_review=False)

        def finish_prediction(*args):
            self.db.upsert([dict(self.record, title='Обновлённый заголовок')])
            return prediction

        with patch('utmn_parser.sentiment.requests.Session') as factory, \
                patch('utmn_parser.sentiment._predict', side_effect=finish_prediction), \
                patch('utmn_parser.sentiment._check_support', return_value=EvidenceReview(supported=True, reason='')):
            session = factory.return_value.__enter__.return_value
            session.get.return_value.json.return_value = {'data': [{'id': 'qwen3-8b-test'}]}
            self.assertEqual(analyze_batch(self.db, 8081, [], 10), 0)
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM sentiment_predictions').fetchone()[0], 0)

    def test_sentiment_support_check_routes_valid_but_unsupported_quote_to_review(self):
        self.db.upsert([self.record])
        prediction = Prediction(assessment_target='ТюмГУ', target_scope='utmn', sentiment='positive',
                                evidence=self.record['title'], needs_review=False)
        reason = 'Цитата описывает событие без оценки университета.'
        with patch('utmn_parser.sentiment.requests.Session') as factory, \
                patch('utmn_parser.sentiment._predict', return_value=prediction), \
                patch('utmn_parser.sentiment._check_support',
                      return_value=EvidenceReview(supported=False, reason=reason)):
            session = factory.return_value.__enter__.return_value
            session.get.return_value.json.return_value = {'data': [{'id': 'qwen3-8b-test'}]}
            self.assertEqual(analyze_batch(self.db, 8081, [], 10), 0)
        with self.db.connect() as db:
            row = db.execute('SELECT status, sentiment, review_reason FROM sentiment_predictions').fetchone()
            self.assertEqual(tuple(row), ('needs_review', 'positive', reason))
        self.assertIsNone(self.db.get(self.record['id'])['sentiment'])

    def test_bad_batch_does_not_partially_import(self):
        bad = dict(self.record, id='bad', lead=None)
        with self.assertRaises(ValueError):
            self.db.upsert([self.record, bad])
        self.assertEqual(self.db.status()['total'], 0)

    def test_unique_url_rolls_back_transaction(self):
        with self.assertRaises(Exception):
            self.db.upsert([self.record, dict(self.record, id='another-id')])
        self.assertEqual(self.db.status()['total'], 0)

    def test_cyrillic_search_and_sql_parameters(self):
        self.db.upsert([dict(self.record, title='Исследования ТюмГУ')])
        self.assertEqual(self.db.search('тюмгу')['total'], 1)
        self.assertEqual(self.db.search("' OR 1=1 --")['total'], 0)
        self.assertEqual(self.db.search(source='missing')['total'], 0)
        self.assertEqual(self.db.search('%')['total'], 0)

    def test_build_retains_imported_records_without_raw(self):
        self.db.upsert([dict(self.record, sentiment='neutral')])
        day = dt.date.fromisoformat(self.record['published_at'][:10])
        records, info = build_dataset(self.cfg, Period(day, day), txt=False)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['sentiment'], 'neutral')
        self.assertEqual(info['database_synced'], 1)
        # A different export period must not delete existing database articles.
        build_dataset(self.cfg, Period(day + dt.timedelta(days=1), day + dt.timedelta(days=1)), txt=False)
        self.assertEqual(self.db.status()['total'], 1)

    def test_lock_blocks_other_thread_and_allows_reentrance(self):
        errors = []
        def attempt():
            try:
                with parser_lock(self.cfg):
                    pass
            except RuntimeError as e:
                errors.append(str(e))
        with parser_lock(self.cfg):
            with parser_lock(self.cfg):
                thread = threading.Thread(target=attempt)
                thread.start()
                thread.join()
        self.assertEqual(len(errors), 1)
        with parser_lock(self.cfg):
            pass

    def test_update_only_advances_successful_sources(self):
        self.cfg.sources = {s: dict(self.cfg.sources[s], enabled=True) for s in ('ria', '72ru')}
        with self.db.connect() as con:
            con.execute("INSERT INTO checkpoints VALUES ('ria','2026-11-09')")
        results = [{'source': 'ria', 'status': 'ok', 'stats': {}},
                   {'source': '72ru', 'status': 'error', 'stats': {'errors': 1}}]
        with patch('utmn_parser.pipeline.crawl', return_value=results) as crawl, patch('utmn_parser.cli.cmd_build'):
            self.assertEqual(update(self.cfg), 'partial')
        period = crawl.call_args.args[2]
        self.assertEqual(period.start, dt.date(2026, 11, 8))
        with self.db.connect() as con:
            rows = list(con.execute('SELECT * FROM checkpoints'))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['day'], period.end.isoformat())
        self.assertEqual(self.db.status()['runs'][0]['status'], 'partial')

    def test_update_failure_does_not_advance_checkpoint(self):
        self.cfg.sources = {'ria': dict(self.cfg.sources['ria'], enabled=True)}
        with patch('utmn_parser.pipeline.crawl', return_value=[]), patch('utmn_parser.cli.cmd_build', side_effect=RuntimeError('test failure')):
            with self.assertRaises(RuntimeError):
                update(self.cfg)
        self.assertEqual(self.db.status()['runs'][0]['status'], 'error')
        with self.db.connect() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM checkpoints').fetchone()[0], 0)

    def test_scheduler_runs_once_and_waits_interval(self):
        scheduler = Scheduler(self.cfg)
        def end_wait(seconds):
            self.assertGreater(seconds, 1790)
            scheduler.stop_event.set()
            return True
        with patch('utmn_parser.monitor.update', return_value='ok') as job, patch.object(scheduler.stop_event, 'wait', side_effect=end_wait):
            scheduler.loop()
        job.assert_called_once_with(self.cfg)
        self.assertFalse(scheduler.running)

    def test_worker_lifetime_lock_does_not_bypass_collection_lock(self):
        with parser_lock(self.cfg, name='worker.lock'):
            with parser_lock(self.cfg):
                failures = []
                def attempt():
                    try:
                        with parser_lock(self.cfg):
                            pass
                    except RuntimeError:
                        failures.append(True)
                thread = threading.Thread(target=attempt)
                thread.start()
                thread.join()
                self.assertEqual(failures, [True])
