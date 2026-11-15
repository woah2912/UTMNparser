"""Contract tests for the backend without parser imports or write access."""
import json
import shutil
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import urlopen

from backend.server import make_server
from backend.store import Store
import test_monitoring as fixtures
import unittest
class StandaloneBackendTests(unittest.TestCase):
    setUp = fixtures.MonitoringTests.setUp

    def test_separate_backend_sees_new_rows_and_worker_state(self):
        self.db.upsert([self.record])
        store = Store(self.db.path)
        server = make_server(store, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            with urlopen(base + '/api/status') as response:
                self.assertEqual(json.load(response)['total'], 1)
            second = dict(self.record, id='second', url='https://example.org/second')
            self.db.upsert([second])
            with self.db.connect() as db:
                db.execute('INSERT INTO worker_state VALUES (1,?)', (json.dumps({'enabled': True, 'running': False, 'interval_minutes': 30}),))
            with urlopen(base + '/api/status') as response:
                status = json.load(response)
            self.assertEqual(status['total'], 2)
            self.assertTrue(status['scheduler']['enabled'])
            with store.connect() as db:
                with self.assertRaises(Exception):
                    db.execute('DELETE FROM articles')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_backend_runs_with_only_its_own_folder_and_standard_library(self):
        import backend
        destination = self.root / 'standalone'
        shutil.copytree(backend.__path__[0], destination / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
        script = ('import sys; sys.path.insert(0, sys.argv[1]); '
                  'from backend.server import make_server; from backend.store import Store; '
                  'print(Store(sys.argv[2]).status()["total"]); '
                  'assert not any(k.startswith("utmn_parser") for k in sys.modules)')
        self.db.upsert([self.record])
        result = subprocess.run([sys.executable, '-I', '-S', '-c', script, str(destination), str(self.db.path)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '1')

    def test_missing_database_returns_503_and_does_not_create_file(self):
        path = self.root / 'missing.sqlite3'
        server = make_server(Store(path), port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(f'http://127.0.0.1:{server.server_port}/health')
            self.assertEqual(error.exception.code, 503)
            error.exception.close()
            self.assertFalse(path.exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
