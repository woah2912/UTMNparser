"""Contract tests for the backend without parser imports or write access."""
import json
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock

import httpx

from backend.server import create_app
from backend.store import Store
import test_monitoring as fixtures


def api_client(store, scheduler=None):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(store, scheduler)),
        base_url='http://testserver',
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
        async with api_client(Store(self.db.path)) as client:
            dashboard = await client.get('/')
            self.assertIn('Медиамониторинг', dashboard.text)
            self.assertEqual(dashboard.headers['cache-control'], 'no-store')
            self.assertEqual(dashboard.headers['x-content-type-options'], 'nosniff')

            result = await client.get('/api/articles', params={'q': 'тюмгу', 'source': 'ria', 'page_size': 1})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['total'], 1)
            self.assertNotIn('text', result.json()['items'][0])
            detail = await client.get('/api/articles/' + self.record['id'])
            self.assertEqual(detail.json()['text'], self.record['text'])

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
