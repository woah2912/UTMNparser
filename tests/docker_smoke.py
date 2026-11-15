"""Run inside the parser image against a disposable /app/data copy."""
import json
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from utmn_parser.config import Config
from utmn_parser.database import Database, database_path
from utmn_parser.monitor import Scheduler


cfg = Config()
db = Database(database_path(cfg))
count = db.import_jsonl(cfg.path('jsonl'))
assert count > 0
assert db.status()['total'] >= count
scheduler = Scheduler(cfg)


def completed_cycle(config):
    assert config is cfg
    scheduler.stop_event.set()
    return 'ok'


with patch('utmn_parser.monitor.update', side_effect=completed_cycle) as collect:
    scheduler.loop()
    collect.assert_called_once()
with db.connect() as con:
    state = json.loads(con.execute('SELECT payload FROM worker_state WHERE id=1').fetchone()[0])
assert not state['running']
assert state['interval_minutes'] == 30

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content('<title>UTMN container test</title><p>OK</p>')
    assert page.title() == 'UTMN container test'
    browser.close()

print(json.dumps({'imported': count, 'sqlite': 'ok', 'scheduler': 'ok', 'chromium': 'ok'}))
