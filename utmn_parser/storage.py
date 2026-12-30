"""Хранилище: сырые записи по источникам (append-only JSONL) и журнал посещённых URL (для дозапуска)."""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("utmn.storage")


def iter_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                log.warning("%s:%d — битая строка JSONL пропущена (%s)", path, n, e)


class JsonlAppender:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def append(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock, open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line)


class VisitedState:
    """Журнал обработанных URL источника: url → последний статус.

    Статусы: relevant | irrelevant | out_of_window | extract_failed | error | robots_blocked
    При изменении объектов заново проверяем irrelevant в текущем периоде.
    """

    FINAL = {"relevant", "irrelevant", "out_of_window", "extract_failed"}

    def __init__(self, path: Path):
        self._app = JsonlAppender(path)
        self.data: dict[str, dict[str, Any]] = {}
        for e in iter_jsonl(path):
            if "url" in e:
                self.data[e["url"]] = e

    def get(self, url: str) -> dict | None:
        return self.data.get(url)

    def add(self, url: str, status: str, **kw: Any) -> None:
        e = {"url": url, "status": status, **kw}
        self.data[url] = e
        self._app.append(e)
