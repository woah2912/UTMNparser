"""Incremental collection, checkpoints and a single background scheduler."""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from zoneinfo import ZoneInfo

from utmn_db.database import Database

from .config import Period
from .locking import parser_lock
from .pipeline import crawl
from .report import build_dataset_report

log = logging.getLogger('utmn.monitor')


def update(cfg):
    with parser_lock(cfg):
        db = Database(cfg.database_path, cfg.sources, cfg.keywords)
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
            checkpoints = {
                row['source']: dt.date.fromisoformat(row['last_successful_date'])
                for row in con.execute('SELECT source, last_successful_date FROM checkpoints')
            }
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
            build_dataset_report(cfg, Period(floor, today))
            successful = [r for r in results if r['status'] == 'ok' and not r.get('stats', {}).get('errors')
                          and not r.get('stats', {}).get('extract_failed')]
            status = 'ok' if len(successful) == len(results) else 'partial'
            with db.connect() as con:
                for r in successful:
                    con.execute("""
                        INSERT INTO checkpoints(source, last_successful_date) VALUES (?, ?)
                        ON CONFLICT(source) DO UPDATE
                        SET last_successful_date=excluded.last_successful_date
                    """, (r['source'], today.isoformat()))
                con.execute('UPDATE runs SET status=?, finished_at=?, details=? WHERE id=?',
                            (status, dt.datetime.now(ZoneInfo(cfg.timezone)).isoformat(),
                             json.dumps({'sources': results}, ensure_ascii=False), run_id))
            return status
        except Exception as e:
            with db.connect() as con:
                con.execute("UPDATE runs SET status='error',finished_at=?,details=? WHERE id=?",
                            (dt.datetime.now(ZoneInfo(cfg.timezone)).isoformat(), json.dumps({'error': str(e)}), run_id))
            raise


def run_worker(cfg):
    """Independent foreground process managed by Docker or systemd."""
    import os
    import signal

    if os.environ.get('UTMN_HEADLESS') == '1':
        cfg.settings.setdefault('playwright', {})['headless'] = True
    interval = float(cfg.settings.get('monitor', {}).get('interval_minutes', 30)) * 60
    stopped = threading.Event()
    with parser_lock(cfg, name='worker.lock'):
        def stop(signum, frame):
            log.info('Остановка worker после текущего сбора')
            stopped.set()

        previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            while not stopped.is_set():
                deadline = time.monotonic() + interval
                try:
                    update(cfg)
                except Exception:
                    log.exception('Ошибка автосбора. Следующий запуск по расписанию')
                remaining = deadline - time.monotonic()
                # Пропускаем такты, которые истекли во время долгого сбора.
                stopped.wait(remaining if remaining > 0 else interval)
        finally:
            for s, handler in previous.items():
                signal.signal(s, handler)
