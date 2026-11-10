"""Разбор дат: ISO, ДД.ММ.ГГГГ, «2 ноября, 17:31», «21:08, 20 октября 2026», «сегодня, 12:30»."""
from __future__ import annotations

import datetime as dt
import re
from functools import lru_cache
from zoneinfo import ZoneInfo

_MONTHS = [("январ", 1), ("феврал", 2), ("март", 3), ("апрел", 4), ("ма", 5), ("июн", 6),
           ("июл", 7), ("август", 8), ("сентябр", 9), ("октябр", 10), ("ноябр", 11), ("декабр", 12)]
_MON = r"(январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")
NUM_RE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\D{1,4}(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
RU_RE = re.compile(r"(?<!\d)(\d{1,2})\s+" + _MON + r"(?:\s+(\d{4}))?", re.I)
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
REL_RE = re.compile(r"(сегодня|вчера)", re.I)


@lru_cache(maxsize=32)
def zone(tz: str) -> ZoneInfo:
    return ZoneInfo(tz)


def _month(word: str) -> int | None:
    w = word.lower()
    for stem, n in _MONTHS:
        if w.startswith(stem):
            return n
    return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def _aware(d: dt.datetime, tz: str) -> dt.datetime:
    z = zone(tz)
    return d.replace(tzinfo=z) if d.tzinfo is None else d.astimezone(z)


def parse_iso(s: str, tz: str) -> dt.datetime | None:
    m = ISO_RE.search(s)
    if not m:
        return None
    v = m.group(0).replace(" ", "T")
    if re.search(r"[+-]\d{4}$", v):
        v = v[:-2] + ":" + v[-2:]
    try:
        return _aware(dt.datetime.fromisoformat(v.replace("Z", "+00:00")), tz)
    except ValueError:
        return None


def parse_date(text: str | None, tz: str = "Asia/Yekaterinburg",
               ref: dt.datetime | None = None) -> dt.datetime | None:
    """Вернуть aware-datetime в поясе tz или None. ref — «сейчас» для дат без года."""
    if not text:
        return None
    s = _clean(str(text))
    z = zone(tz)
    ref = (ref or dt.datetime.now(z)).astimezone(z)

    d = parse_iso(s, tz)
    if d:
        return d

    m = NUM_RE.search(s)
    if m:
        day, mon, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
        try:
            return dt.datetime(year, mon, day, hh, mm, ss, tzinfo=z)
        except ValueError:
            pass

    m = RU_RE.search(s)
    if m:
        day, mon = int(m.group(1)), _month(m.group(2))
        year = int(m.group(3)) if m.group(3) else None
        rest = s[:m.start()] + " " + s[m.end():]
        t = TIME_RE.search(rest)
        hh, mm = (int(t.group(1)), int(t.group(2))) if t else (0, 0)
        if mon:
            try:
                if year is None:
                    year = ref.year
                    cand = dt.datetime(year, mon, day, hh, mm, tzinfo=z)
                    if cand > ref + dt.timedelta(days=2):
                        cand = cand.replace(year=year - 1)
                    return cand
                return dt.datetime(year, mon, day, hh, mm, tzinfo=z)
            except ValueError:
                pass

    m = REL_RE.search(s)
    if m:
        base = ref.date() if m.group(1).lower() == "сегодня" else ref.date() - dt.timedelta(days=1)
        t = TIME_RE.search(s)
        hh, mm = (int(t.group(1)), int(t.group(2))) if t else (0, 0)
        return dt.datetime(base.year, base.month, base.day, hh, mm, tzinfo=z)
    return None


def date_from_url(url: str, regex: str | None) -> dt.date | None:
    if not regex:
        return None
    m = re.search(regex, url)
    if not m:
        return None
    try:
        y, mo, d = (int(x) for x in m.groups()[:3])
        return dt.date(y, mo, d)
    except (ValueError, TypeError):
        return None


def to_iso(d: dt.datetime | None) -> str | None:
    return d.isoformat(timespec="seconds") if d else None
