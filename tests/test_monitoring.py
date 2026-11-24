import copy
import datetime as dt
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from utmn_parser.config import Config, Period
from utmn_parser.database import Database, database_path
from utmn_parser.locking import parser_lock
from utmn_parser.monitor import Scheduler, update
from utmn_parser.pipeline import build_dataset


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
            'sentiment_candidate': 'neutral', 'sentiment_candidate_score': 0.0,
            'sentiment_candidate_hits': {}, 'sentiment': None, 'topic': None, 'topic_primary': None,
            'text_hash': 'a' * 40, 'dup_group': 'ria-test-fixture', 'dup_group_size': 1,
            'is_dup_canonical': True, 'similar_articles': [], 'parser_version': 'test',
        }
        self.db = Database(database_path(self.cfg))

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
