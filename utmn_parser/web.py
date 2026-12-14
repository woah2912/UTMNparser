"""Compatibility launcher; standalone backend lives in backend/."""
import uvicorn

from backend.server import create_app
from backend.store import Store
from .database import Database, database_path
from .locking import parser_lock
from .monitor import Scheduler


def serve(cfg, host='127.0.0.1', port=8000, scheduled=True):
    scheduler = Scheduler(cfg) if scheduled else None
    path = database_path(cfg)
    config = uvicorn.Config(create_app(Store(path), scheduler), host=host, port=port)
    server = uvicorn.Server(config)
    try:
        with config.bind_socket() as listener:
            with parser_lock(cfg):
                imported = Database(path, cfg).import_jsonl(cfg.path('jsonl'))
            print(f'Imported {imported} articles.', flush=True)
            if scheduler:
                scheduler.start()
            server.run(sockets=[listener])
    except KeyboardInterrupt:
        pass
    finally:
        if scheduler:
            scheduler.stop()
