"""Contract tests for the standalone dashboard API."""
from io import BytesIO
import json
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock

import httpx
from docx import Document

from backend.server import create_app
from backend.store import Store
from utmn_parser.monitoring_schema import article_revision
import test_monitoring as fixtures


def api_client(store, scheduler=None, base_url='http://testserver'):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(store, scheduler)),
        base_url=base_url,
    )


class StandaloneBackendTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.MonitoringTests.setUp

    async def test_separate_backend_sees_new_rows_and_worker_state(self):
        self.db.upsert([self.record])
        store = Store(self.db.path)
        async with api_client(store) as client:
            response = await client.get('/api/status')
            self.assertEqual(response.json()['total'], 1)
            second = dict(self.record, id='second', url='https://example.org/second')
            self.db.upsert([second])
            with self.db.connect() as db:
                db.execute('INSERT INTO worker_state VALUES (1,?)', (json.dumps({'enabled': True, 'running': False, 'interval_minutes': 30}),))
            health = await client.get('/health')
            status = await client.get('/api/status')
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), status.json())
        self.assertEqual(status.json()['total'], 2)
        self.assertTrue(status.json()['scheduler']['enabled'])
        with store.connect() as db:
            with self.assertRaises(Exception):
                db.execute('DELETE FROM articles')

    def test_backend_runs_without_parser_package(self):
        import backend
        destination = self.root / 'standalone'
        shutil.copytree(backend.__path__[0], destination / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
        script = ('import sys; sys.path.insert(0, sys.argv[1]); '
                  'from backend.server import app; '
                  'assert "/api/status" in app.openapi()["paths"]; '
                  'assert not any(k.startswith("utmn_parser") for k in sys.modules)')
        result = subprocess.run([sys.executable, '-I', '-c', script, str(destination)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_missing_database_returns_503_and_does_not_create_file(self):
        path = self.root / 'missing.sqlite3'
        async with api_client(Store(path)) as client:
            with self.assertLogs('backend', 'ERROR'):
                response = await client.get('/health')
            self.assertEqual(response.status_code, 503)
            self.assertIn('База пока недоступна', response.json()['error'])
            self.assertEqual((await client.get('/')).status_code, 200)
        self.assertFalse(path.exists())

    async def test_http_list_detail_and_validation(self):
        self.db.upsert([self.record])
        with self.db.connect() as db:
            db.execute("UPDATE articles SET payload=json_set(payload,'$.sentiment_candidate','positive')")
        async with api_client(Store(self.db.path)) as client:
            dashboard = await client.get('/')
            self.assertIn('Медиамониторинг', dashboard.text)
            self.assertEqual(dashboard.headers['cache-control'], 'no-store')
            self.assertEqual(dashboard.headers['x-content-type-options'], 'nosniff')

            result = await client.get('/api/articles', params={'q': 'тюмгу', 'source': 'ria', 'page_size': 1})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['total'], 1)
            self.assertNotIn('text', result.json()['items'][0])
            self.assertNotIn('sentiment_candidate', result.json()['items'][0])
            detail = await client.get('/api/articles/' + self.record['id'])
            self.assertEqual(detail.json()['text'], self.record['text'])
            self.assertNotIn('sentiment_candidate', detail.json())

            for params in ({'page': -1}, {'page_size': 101}, {'page': 'a'}, {'page': 2**64}):
                with self.subTest(params=params):
                    error = await client.get('/api/articles', params=params)
                    self.assertEqual(error.status_code, 400)
                    self.assertEqual(error.json(), {'error': 'page >= 1, page_size от 1 до 100'})
            missing = await client.get('/api/articles/missing')
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json(), {'error': 'Статья не найдена'})
            unknown = await client.get('/unknown')
            self.assertEqual(unknown.status_code, 404)
            self.assertEqual(unknown.json(), {'error': 'Не найдено'})

            spec = (await client.get('/openapi.json')).json()
            self.assertIn('/api/articles/{article_id}', spec['paths'])
            self.assertEqual((await client.get('/docs')).status_code, 200)

    async def test_local_scheduler_status_takes_priority(self):
        scheduler = Mock()
        scheduler.status.return_value = {'enabled': True, 'running': True}
        async with api_client(Store(self.db.path), scheduler) as client:
            response = await client.get('/api/status')
        self.assertEqual(response.json()['scheduler'], scheduler.status.return_value)

    def insert_forecast(self, *, status='needs_review', version='utmn-v2', created='2026-12-13T00:00:00+00:00'):
        a = self.record
        signature = article_revision(a['title'], a['lead'], a['text'])
        with self.db.connect() as db:
            db.execute("""
                INSERT INTO sentiment_predictions(
                    article_id, object_id, model, prompt_version, input_hash, sentiment,
                    evidence, status, review_reason, created_at, article_revision
                ) VALUES (?, 'utmn', 'qwen', ?, 'fixture', 'positive', ?, ?, 'Цитата требует проверки', ?, ?)
            """, (a['id'], version, a['title'], status, created, signature))

    async def test_review_filters_forecast_and_saves_only_manual_sentiment(self):
        self.db.upsert([self.record])
        self.insert_forecast(status='predicted', version='utmn-v1', created='2026-12-12T00:00:00+00:00')
        self.insert_forecast()
        article = '/api/articles/' + self.record['id']
        async with api_client(Store(self.db.path), base_url='http://127.0.0.1:8000') as client:
            detail = (await client.get(article)).json()
            self.assertTrue(detail['can_review'])
            self.assertEqual(detail['sentiment_prediction']['prompt_version'], 'utmn-v2')
            self.assertEqual(detail['sentiment_prediction']['evidence'], self.record['title'])
            filters = {'review':'needs_review', 'sentiment':'positive', 'from':'2026-11-09', 'to':'2026-11-09'}
            query = await client.get('/api/articles', params=filters)
            self.assertEqual(query.json()['total'], 1)
            self.assertEqual((await client.get('/api/articles', params={'from':'2026-11-10'})).json()['total'], 0)
            payload = {'sentiment':'negative','revision':detail['revision'],'previous_sentiment':None}
            remote = await client.put(article+'/sentiment', json=payload, headers={'Origin':'https://example.net'})
            self.assertEqual(remote.status_code, 403)
            saved = await client.put(article+'/sentiment', json=payload)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((await client.put(article+'/sentiment', json=payload)).status_code, 200)
            conflicting = await client.put(article+'/sentiment', json=dict(payload, sentiment='neutral'))
            self.assertEqual(conflicting.status_code, 409)
            self.assertEqual((await client.get('/api/articles', params=filters)).json()['total'], 0)
            confirmed = (await client.get('/api/articles', params={'review':'confirmed','sentiment':'negative'})).json()
            self.assertEqual(confirmed['total'], 1)
            self.assertEqual(confirmed['items'][0]['sentiment_prediction']['sentiment'], 'positive')
        self.assertEqual(self.db.get(self.record['id'])['sentiment'], 'negative')

    async def test_changed_article_hides_forecast_and_rejects_stale_review(self):
        self.db.upsert([self.record])
        self.insert_forecast()
        article = '/api/articles/' + self.record['id']
        async with api_client(Store(self.db.path), base_url='http://127.0.0.1:8000') as client:
            old = (await client.get(article)).json()
            self.db.upsert([dict(self.record, title='Обновлённый заголовок')])
            current = (await client.get(article)).json()
            self.assertIsNone(current['sentiment_prediction'])
            self.assertEqual(current['review_state'], 'pending')
            response = await client.put(article+'/sentiment', json={
                'sentiment':'positive','revision':old['revision'],'previous_sentiment':None})
            self.assertEqual(response.status_code, 409)

    async def test_staff_object_scope_and_report_export(self):
        first = dict(self.record, title='ТюмГУ открыл Музей науки', sentiment='positive')
        copy = dict(first, id='copy', url='https://example.org/copy', title='Новый Музей науки')
        unrelated = dict(first, id='other', url='https://example.org/other', title='Работа Музей наукиведения')
        self.db.upsert([first, copy, unrelated])
        doc = {'name': 'Музей', 'role': 'organization', 'variants': ['Музей науки', 'музей НАУКИ']}
        async with api_client(Store(self.db.path), base_url='http://127.0.0.1:8000') as client:
            self.assertIn('<title>Медиамониторинг · ТюмГУ</title>', (await client.get('/staff')).text)
            created = await client.post('/api/staff/objects', json=doc)
            self.assertEqual(created.status_code, 201)
            target = created.json()
            self.assertEqual(target['variants'], ['Музей науки'])
            self.assertEqual((await client.post('/api/staff/objects', json=doc)).status_code, 409)

            edited = await client.put('/api/staff/objects/' + target['id'],
                                      json=dict(doc, name='Музей ТюмГУ'))
            self.assertEqual(edited.status_code, 200)
            filters = {'object_id': target['id'], 'sources': [self.record['source']]}
            pubs = (await client.post('/api/staff/publications', json=filters)).json()
            self.assertEqual({row['id'] for row in pubs['items']}, {first['id'], 'copy'})
            self.assertTrue(all(row['sentiment'] is None for row in pubs['items']))
            detail = (await client.get('/api/articles/' + first['id'],
                                       params={'object_id': target['id']})).json()
            self.assertFalse(detail['can_review'])
            self.assertIsNone(detail['sentiment'])
            report = {'filters': filters}
            preview = (await client.post('/api/staff/report/preview', json=report)).json()
            self.assertEqual((preview['matched'], preview['total']), (2, 1))
            excluded_id = preview['items'][0]['id']
            report['excluded'] = [excluded_id]
            remaining = (await client.post('/api/staff/report/preview', json=report)).json()
            self.assertEqual(remaining['total'], 1)
            remaining_id = remaining['items'][0]['id']
            self.assertNotEqual(remaining_id, excluded_id)
            download = await client.post('/api/staff/report', json=report)
            self.assertEqual(download.status_code, 200)
            self.assertIn('attachment', download.headers['content-disposition'])
            report_doc = Document(BytesIO(download.content))
            headings = [p.text for p in report_doc.paragraphs if p.style.name == 'Heading 1']
            self.assertEqual(headings, ['Выводы', 'Параметры запроса', 'Ключевые показатели',
                                        'Динамика упоминаний', 'Тематика', 'Источники'])
            parameters, metrics, themes, sources = [
                {row.cells[0].text: row.cells[1].text for row in table.rows[1:]}
                for table in report_doc.tables
            ]
            self.assertEqual(parameters['Объект мониторинга'], 'Музей ТюмГУ')
            self.assertEqual(metrics['Найдено публикаций'], '2')
            self.assertEqual(metrics['Включено в отчёт'], '1')
            self.assertEqual(metrics['Исключено вручную'], '1')
            self.assertEqual(metrics['Без оценки'], '1')
            self.assertEqual(themes[self.record['topic_candidates'][0]], '1')
            self.assertEqual(sources[self.record['source_name']], '1')
            self.assertEqual(len(report_doc.inline_shapes), 3)
            self.assertEqual((await client.post('/api/staff/report', json=dict(
                report, excluded=[excluded_id, remaining_id]))).status_code, 400)
        self.assertEqual(self.db.get(first['id'])['sentiment'], 'positive')
