"""Compatibility launcher; standalone backend lives in backend/."""
from backend.server import make_server as backend_server
from backend.store import Store
from .database import Database, database_path
from .locking import parser_lock
from .monitor import Scheduler


def make_server(cfg, host='127.0.0.1', port=8000, scheduler=None):
    return backend_server(Store(database_path(cfg)), host, port, scheduler)


def serve(cfg, host='127.0.0.1', port=8000, scheduled=True):
    scheduler = Scheduler(cfg) if scheduled else None
    server = make_server(cfg, host, port, scheduler)
    try:
        with parser_lock(cfg):
            database = Database(database_path(cfg))
            imported = database.import_jsonl(cfg.path('jsonl'))
        print(f'Imported {imported} articles. Dashboard: http://{host}:{server.server_port}', flush=True)
        if scheduler:
            scheduler.start()
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if scheduler:
            scheduler.stop()
        server.server_close()
