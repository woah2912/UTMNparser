"""Incremental collection, checkpoints and a single background scheduler."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import threading
import time
from zoneinfo import ZoneInfo

from .config import Period
from .database import Database, database_path
from .locking import parser_lock

log = logging.getLogger('utmn.monitor')


def update(cfg):
    from .pipeline import crawl
    from .cli import cmd_build

    with parser_lock(cfg):
        db = Database(database_path(cfg), cfg)
        db.import_jsonl(cfg.path('jsonl'))
        now = dt.datetime.now(ZoneInfo(cfg.timezone))
        today = now.date()
        monitor = cfg.settings.get('monitor', {})
        overlap = max(1, int(monitor.get('overlap_days', 1)))
        floor = cfg.period(extended=True).start
        default_start = min(today, cfg.period(extended=True).end)
        with db.connect() as con:
            # A running record under an acquired process lock means the previous process died.
            con.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'", (now.isoformat(),))
            run_id = con.execute("INSERT INTO runs(started_at,status) VALUES (?,'running')", (now.isoformat(),)).lastrowid
            checkpoints = {r['source']: dt.date.fromisoformat(r['day']) for r in con.execute('SELECT * FROM checkpoints')}
        results = []
        try:
            # Sources sharing the same checkpoint retain the parser's parallel execution.
            groups = {}
            for sid in cfg.select_sources():
                last = checkpoints.get(sid)
                if last is None:
                    state = cfg.path('state_dir') / f'{sid}_last_run.json'
                    if state.exists():
                        try:
                            saved = json.loads(state.read_text(encoding='utf-8'))
                            if saved.get('status') == 'ok':
                                last = dt.date.fromisoformat(saved['period_to'])
                        except (KeyError, ValueError, TypeError):
                            pass
                start = max(floor, min(today, last or default_start) - dt.timedelta(days=overlap))
                groups.setdefault(start, []).append(sid)
            if not groups:
                raise ValueError('Нет включённых источников в sources.yaml')
            for start, sources in groups.items():
                results.extend(crawl(cfg, sources, Period(start, today)))
            args = argparse.Namespace(extended=True, date_from=floor.isoformat(), date_to=today.isoformat(), no_txt=True)
            cmd_build(cfg, args)
            successful = [r for r in results if r['status'] == 'ok' and not r.get('stats', {}).get('errors')
                          and not r.get('stats', {}).get('extract_failed')]
            status = 'ok' if len(successful) == len(results) else 'partial'
            with db.connect() as con:
                for r in successful:
                    con.execute('INSERT INTO checkpoints(source,day) VALUES (?,?) ON CONFLICT(source) DO UPDATE SET day=excluded.day',
                                (r['source'], today.isoformat()))
                con.execute('UPDATE runs SET status=?, finished_at=?, details=? WHERE id=?',
                            (status, dt.datetime.now(ZoneInfo(cfg.timezone)).isoformat(),
                             json.dumps({'sources': results}, ensure_ascii=False), run_id))
            return status
        except Exception as e:
            with db.connect() as con:
                con.execute("UPDATE runs SET status='error',finished_at=?,details=? WHERE id=?",
                            (dt.datetime.now(ZoneInfo(cfg.timezone)).isoformat(), json.dumps({'error': str(e)}), run_id))
            raise


class Scheduler:
    def __init__(self, cfg):
        self.cfg = cfg
        self.interval = float(cfg.settings.get('monitor', {}).get('interval_minutes', 30)) * 60
        if self.interval < 60:
            raise ValueError('Интервал должен быть не меньше минуты')
        self.stop_event = threading.Event()
        self.thread = None
        self.next_run = None
        self.running = False
        self.last_error = None

    def publish_status(self):
        data = self.status()
        data['enabled'] = True
        data['updated_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
        with Database(database_path(self.cfg), self.cfg).connect() as con:
            con.execute('INSERT INTO worker_state(id,payload) VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                        (json.dumps(data),))

    def start(self):
        self.thread = threading.Thread(target=self.loop, name='monitor-scheduler', daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stop_event.is_set():
            deadline = time.monotonic() + self.interval
            self.next_run = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.interval)).isoformat()
            self.running = True
            try:
                self.publish_status()
                update(self.cfg)
                self.last_error = None
            except Exception as e:
                self.last_error = str(e)
                log.exception('Ошибка автосбора; следующий запуск будет выполнен по расписанию')
            finally:
                self.running = False
            # Long jobs skip missed slots; never run overlapping jobs or a burst of catch-ups.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                remaining = self.interval
                self.next_run = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=remaining)).isoformat()
            try:
                self.publish_status()
            except Exception:
                log.exception('Не удалось сохранить состояние планировщика')
            self.stop_event.wait(remaining)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def status(self):
        return {'enabled': self.thread is not None, 'running': self.running,
                'interval_minutes': self.interval / 60, 'next_run': self.next_run, 'error': self.last_error}


def run_worker(cfg):
    """Independent foreground process managed by Docker or systemd."""
    import os
    import signal

    if os.environ.get('UTMN_HEADLESS') == '1':
        cfg.playwright['headless'] = True
    with parser_lock(cfg, name='worker.lock'):
        with parser_lock(cfg):
            Database(database_path(cfg), cfg).import_jsonl(cfg.path('jsonl'))
        scheduler = Scheduler(cfg)
        def stop(signum, frame):
            log.info('Остановка worker после текущего сбора')
            scheduler.stop_event.set()
        previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            scheduler.loop()
        finally:
            with Database(database_path(cfg), cfg).connect() as con:
                con.execute('INSERT INTO worker_state(id,payload) VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                            (json.dumps({'enabled': False, 'running': False}),))
            for s, handler in previous.items():
                signal.signal(s, handler)
