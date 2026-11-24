"""HTTP-загрузка: robots.txt, rate limiting по хостам, повторы, детект антибот-заглушек."""
from __future__ import annotations

import gzip
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests
from protego import Protego

log = logging.getLogger("utmn.http")

RETRY_STATUSES = {429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


class FetchError(Exception):
    def __init__(self, url: str, reason: str, status: int | None = None):
        super().__init__(f"{reason} [{status}] {url}" if status else f"{reason} {url}")
        self.url, self.reason, self.status = url, reason, status


class RobotsDisallowed(FetchError):
    pass


class AntiBotDetected(FetchError):
    pass


@dataclass
class Page:
    url: str               # итоговый URL (после редиректов)
    requested_url: str
    status: int
    content: bytes
    headers: dict = field(default_factory=dict)
    elapsed: float = 0.0
    _text: str | None = None

    @property
    def text(self) -> str:
        if self._text is None:
            self._text = decode_body(self.content, self.headers.get("content-type", ""))
        return self._text


def decode_body(content: bytes, content_type: str = "") -> str:
    if content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except OSError:
            pass
    enc = None
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    if m:
        enc = m.group(1)
    if not enc:
        m2 = re.search(rb"""<meta[^>]+charset=["']?([\w-]+)""", content[:4096], re.I) or \
            re.search(rb"""<\?xml[^>]+encoding=["']([\w-]+)""", content[:200], re.I)
        if m2:
            enc = m2.group(1).decode("ascii", "ignore")
    try:
        return content.decode(enc or "utf-8", errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


def host_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


class HostLimiter:
    """Минимальный интервал между запросами к одному хосту (потокобезопасно)."""

    def __init__(self):
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str, delay: float) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(host, 0.0))
            self._next[host] = slot + delay
        pause = slot - now
        if pause > 0:
            time.sleep(pause)


@dataclass
class RobotsEntry:
    origin: str
    status: int | None
    mode: str                      # rules | allow_all | disallow_all
    parser: Protego | None = None
    raw: str = ""
    note: str = ""
    agents: set[str] = field(default_factory=set)


class RobotsCache:
    """Кэш robots.txt по origin. Отказ в доступе и ошибки сервера останавливают обход."""

    def __init__(self, user_agent: str, robots_agent: str, limiter: HostLimiter,
                 timeout: float = 20, delay: float = 1.0):
        self.user_agent, self.agent = user_agent, robots_agent
        self.limiter, self.timeout, self.delay = limiter, timeout, delay
        self._data: dict[str, RobotsEntry] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._glock = threading.Lock()

    def entry(self, url: str) -> RobotsEntry:
        origin = origin_of(url)
        with self._glock:
            if origin in self._data:
                return self._data[origin]
            lock = self._locks.setdefault(origin, threading.Lock())
        with lock:
            if origin in self._data:
                return self._data[origin]
            e = self._fetch(origin)
            with self._glock:
                self._data[origin] = e
            return e

    def _fetch(self, origin: str, attempts: int = 3) -> RobotsEntry:
        url = origin + "/robots.txt"
        r = None
        for i in range(attempts):
            self.limiter.wait(host_of(url), self.delay)
            try:
                r = requests.get(url, headers={"User-Agent": self.user_agent}, timeout=self.timeout)
                break
            except requests.RequestException as e:
                if i < attempts - 1:
                    log.info("robots.txt %s: %s, повтор", url, e.__class__.__name__)
                    time.sleep(2 ** (i + 1))
                    continue
                log.warning("robots.txt недоступен (%s): %s — считаем, что обход запрещён", url, e)
                return RobotsEntry(origin, None, "disallow_all", note=f"network error: {e.__class__.__name__}")
        if r.status_code >= 500:
            return RobotsEntry(origin, r.status_code, "disallow_all", note="5xx")
        if r.status_code in (401, 403, 429):
            return RobotsEntry(origin, r.status_code, "disallow_all", note="нет доступа к robots.txt")
        if r.status_code >= 400:
            return RobotsEntry(origin, r.status_code, "allow_all", note="robots.txt отсутствует")
        content_type = r.headers.get("content-type", "")
        text = decode_body(r.content, content_type)
        if "text/html" in content_type.lower() or text.lstrip("\ufeff \t\r\n").startswith("<"):
            return RobotsEntry(origin, r.status_code, "disallow_all", raw=text[:2000],
                               note="вместо robots.txt получен HTML")
        agents = {m.strip().lower() for m in re.findall(r"(?im)^\s*user-agent\s*:\s*(.+?)\s*$", text)}
        return RobotsEntry(origin, r.status_code, "rules", Protego.parse(text), text, agents=agents)

    def allowed(self, url: str, agent: str | None = None) -> bool:
        e = self.entry(url)
        if e.mode == "allow_all":
            return True
        if e.mode == "disallow_all":
            return False
        return e.parser.can_fetch(url, agent or self.agent)

    def crawl_delay(self, url: str) -> float | None:
        e = self.entry(url)
        if e.mode != "rules":
            return None
        try:
            d = e.parser.crawl_delay(self.agent)
        except Exception:  # noqa: BLE001
            d = None
        return float(d) if d else None

    def ai_optout(self, url: str, agents: list[str]) -> list[str]:
        """AI-агенты, которым robots.txt ЯВНО (отдельной группой) запрещает корень сайта."""
        e = self.entry(url)
        if e.mode != "rules":
            return []
        root = origin_of(url) + "/"
        return [a for a in agents if a.lower() in e.agents and not e.parser.can_fetch(root, a)]


class Fetcher:
    """Статическая загрузка (requests). Один экземпляр на поток/источник."""

    def __init__(self, http_cfg: dict, limiter: HostLimiter, robots: RobotsCache | None,
                 antibot_cfg: dict | None = None, source_delay: float | None = None):
        self.cfg = http_cfg
        self.limiter, self.robots = limiter, robots
        self.timeout = float(http_cfg.get("timeout", 30))
        self.max_retries = int(http_cfg.get("max_retries", 3))
        self.backoff = float(http_cfg.get("backoff_base", 2.0))
        self.default_delay = float(http_cfg.get("default_delay", 1.5))
        self.jitter = float(http_cfg.get("jitter", 0.5))
        self.source_delay = source_delay
        ab = antibot_cfg or {}
        self.antibot_sigs = [s.encode() for s in ab.get("signatures", [])]
        self.antibot_redirects = ab.get("redirect_markers", [])
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": http_cfg.get("user_agent", "UTMNMediaBot/0.1"),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
        })
        self.stats = {"requests": 0, "bytes": 0, "retries": 0, "errors": 0, "net_time": 0.0}

    # ------------------------------------------------------------------
    def delay_for(self, url: str) -> float:
        d = max(self.default_delay, self.source_delay or 0.0)
        if self.robots:
            cd = self.robots.crawl_delay(url)
            if cd:
                d = max(d, cd)
        return d + random.uniform(0, self.jitter)

    def check_robots(self, url: str) -> None:
        if self.robots and not self.robots.allowed(url):
            raise RobotsDisallowed(url, "запрещено robots.txt")

    def get(self, url: str) -> Page:
        self.check_robots(url)
        page = self._get_with_retries(url)
        if page.url != url:
            self.check_robots(page.url)
        self.check_antibot(page)
        return page

    def check_antibot(self, page: Page) -> None:
        low_url = page.url.lower()
        if any(m in low_url for m in self.antibot_redirects):
            raise AntiBotDetected(page.requested_url, "редирект на капчу", page.status)
        head = page.content[:20000]
        if any(sig in head for sig in self.antibot_sigs):
            raise AntiBotDetected(page.requested_url, "страница антибот-защиты", page.status)

    def _get_with_retries(self, url: str) -> Page:
        host = host_of(url)
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait(host, self.delay_for(url))
            t0 = time.monotonic()
            try:
                r = self.session.get(url, timeout=self.timeout, allow_redirects=True)
                dt_ = time.monotonic() - t0
                self.stats["requests"] += 1
                self.stats["net_time"] += dt_
                self.stats["bytes"] += len(r.content)
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as e:
                last_exc = e
                self.stats["requests"] += 1
                if attempt < self.max_retries:
                    self.stats["retries"] += 1
                    wait = self.backoff ** (attempt + 1) + random.uniform(0, 1)
                    log.info("сетевая ошибка %s (%s), повтор через %.1f c", url, e.__class__.__name__, wait)
                    time.sleep(wait)
                    continue
                self.stats["errors"] += 1
                raise FetchError(url, f"сетевая ошибка: {e.__class__.__name__}") from e

            if r.status_code in RETRY_STATUSES and attempt < self.max_retries:
                self.stats["retries"] += 1
                wait = self.backoff ** (attempt + 1) + random.uniform(0, 1)
                ra = r.headers.get("Retry-After")
                if ra and ra.isdigit():
                    wait = max(wait, min(float(ra), 120.0))
                log.info("HTTP %s на %s, повтор через %.1f c", r.status_code, url, wait)
                time.sleep(wait)
                continue
            if r.status_code >= 400:
                self.stats["errors"] += 1
                raise FetchError(url, "HTTP-ошибка", r.status_code)
            return Page(url=r.url, requested_url=url, status=r.status_code, content=r.content,
                        headers={k.lower(): v for k, v in r.headers.items()}, elapsed=dt_)
        self.stats["errors"] += 1
        raise FetchError(url, f"исчерпаны повторы: {last_exc!r}")

    def close(self) -> None:
        self.session.close()
