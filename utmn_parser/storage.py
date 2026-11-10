"""Хранилище: сырые записи по источникам (append-only JSONL) и журнал посещённых URL (для дозапуска)."""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("utmn.storage")


def read_jsonl(path: Path) -> list[dict]:
    out = []
    if not path.exists():
        return out
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                log.warning("%s:%d — битая строка JSONL пропущена (%s)", path, n, e)
    return out


def write_jsonl_atomic(path: Path, records: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    n = 0
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
    os.replace(tmp, path)
    return n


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
    Повторно не загружаются: relevant, irrelevant, out_of_window, extract_failed (если не --refresh).
    """

    FINAL = {"relevant", "irrelevant", "out_of_window", "extract_failed"}

    def __init__(self, path: Path):
        self._app = JsonlAppender(path)
        self.data: dict[str, dict[str, Any]] = {}
        for e in read_jsonl(path):
            if "url" in e:
                self.data[e["url"]] = e

    def get(self, url: str) -> dict | None:
        return self.data.get(url)

    def add(self, url: str, status: str, **kw: Any) -> None:
        e = {"url": url, "status": status, **kw}
        self.data[url] = e
        self._app.append(e)
