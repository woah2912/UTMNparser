"""Загрузка YAML-конфигов и работа с периодом сбора."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _to_date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v))


@dataclass(frozen=True)
class Period:
    start: dt.date  # включительно
    end: dt.date    # включительно

    def contains(self, d: dt.date | dt.datetime | None, margin_days: int = 0) -> bool:
        if d is None:
            return False
        if isinstance(d, dt.datetime):
            d = d.date()
        m = dt.timedelta(days=margin_days)
        return self.start - m <= d <= self.end + m

    def days(self, newest_first: bool = True) -> Iterator[dt.date]:
        n = (self.end - self.start).days
        rng = range(n, -1, -1) if newest_first else range(0, n + 1)
        for i in rng:
            yield self.start + dt.timedelta(days=i)

    def months(self) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        y, m = self.start.year, self.start.month
        while (y, m) <= (self.end.year, self.end.month):
            out.append((y, m))
            m += 1
            if m > 12:
                y, m = y + 1, 1
        return out

    def years(self) -> list[int]:
        return list(range(self.start.year, self.end.year + 1))

    def __str__(self) -> str:
        return f"{self.start:%d.%m.%Y}–{self.end:%d.%m.%Y}"


class Config:
    def __init__(self, config_dir: Path | str = CONFIG_DIR):
        self.dir = Path(config_dir)
        self.settings = load_yaml(self.dir / "settings.yaml")
        self.sources: dict[str, dict[str, Any]] = {
            str(k): v for k, v in load_yaml(self.dir / "sources.yaml").get("sources", {}).items()
        }
        self.keywords = load_yaml(self.dir / "keywords.yaml")
        self.taxonomy = load_yaml(self.dir / "taxonomy.yaml")

        ua = self.http.get("user_agent", "")
        try:
            ua.encode("latin-1")
        except UnicodeEncodeError as e:
            raise ValueError(f"http.user_agent должен быть латиницей (требование HTTP-заголовков): {ua!r}") from e

    # ---- sections -------------------------------------------------------
    @property
    def http(self) -> dict[str, Any]:
        return self.settings.get("http", {})

    @property
    def robots(self) -> dict[str, Any]:
        return self.settings.get("robots", {})

    @property
    def antibot(self) -> dict[str, Any]:
        return self.settings.get("antibot", {})

    @property
    def playwright(self) -> dict[str, Any]:
        return self.settings.get("playwright", {})

    @property
    def extract(self) -> dict[str, Any]:
        return self.settings.get("extract", {})

    @property
    def dedup(self) -> dict[str, Any]:
        return self.settings.get("dedup", {})

    @property
    def report(self) -> dict[str, Any]:
        return self.settings.get("report", {})

    @property
    def timezone(self) -> str:
        return self.settings.get("period", {}).get("timezone", "Asia/Yekaterinburg")

    @property
    def min_articles(self) -> int:
        return int(self.settings.get("period", {}).get("min_articles", 0))

    @property
    def auto_extend(self) -> bool:
        return bool(self.settings.get("period", {}).get("auto_extend", False))

    def path(self, key: str) -> Path:
        p = Path(self.settings.get("output", {})[key])
        return p if p.is_absolute() else ROOT / p

    # ---- period ---------------------------------------------------------
    def period(self, extended: bool = False, date_from: str | None = None,
               date_to: str | None = None) -> Period:
        p = self.settings.get("period", {})
        if extended:
            start = _to_date(p.get("extended_date_from", p["date_from"]))
            end = _to_date(p.get("extended_date_to", p["date_to"]))
        else:
            start, end = _to_date(p["date_from"]), _to_date(p["date_to"])
        if date_from:
            start = _to_date(date_from)
        if date_to:
            end = _to_date(date_to)
        if start > end:
            raise ValueError(f"date_from {start} позже date_to {end}")
        return Period(start, end)

    # ---- sources --------------------------------------------------------
    def select_sources(self, names: list[str] | None = None, stage: str | None = None,
                       include_disabled: bool = False) -> list[str]:
        if names:
            unknown = [n for n in names if n not in self.sources]
            if unknown:
                raise KeyError(f"Неизвестные источники: {unknown}. Есть: {list(self.sources)}")
            return names
        out = []
        for sid, s in self.sources.items():
            st = s.get("stage")
            if stage == "pilot" and st != "pilot":
                continue
            if stage == "regional" and int(s.get("priority", 1)) != 1:
                continue
            if stage == "federal" and int(s.get("priority", 1)) != 2:
                continue
            if not include_disabled and not s.get("enabled", False):
                continue
            out.append(sid)
        return out
