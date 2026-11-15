"""OS lock released even after process termination; reentrant within one thread."""
import functools
import threading
from contextlib import contextmanager

_local = threading.local()


@contextmanager
def parser_lock(cfg, name='parser.lock'):
    held = getattr(_local, 'held', set())
    if name in held:
        yield
        return
    path = cfg.path('state_dir') / name
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open('a+b')
    try:
        f.seek(0, 2)
        if not f.tell():
            f.write(b'0')
            f.flush()
        f.seek(0)
        try:
            import os
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise RuntimeError('Другой процесс уже собирает или пересобирает данные') from e
        _local.held = held | {name}
        try:
            yield
        finally:
            _local.held = held
    finally:
        f.close()


def exclusive(fn):
    @functools.wraps(fn)
    def wrapped(cfg, *args, **kwargs):
        with parser_lock(cfg):
            return fn(cfg, *args, **kwargs)
    return wrapped
