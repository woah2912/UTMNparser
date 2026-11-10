"""JS-рендеринг через Playwright (для источников с render: js).

Интерфейс совместим с http.Fetcher.get(): те же проверки robots.txt, лимиты и детект антибот-заглушек.
Playwright не обходит антибот-защиту: если сайт отдаёт проверку на бота, источник останавливается.
"""
from __future__ import annotations

import logging
import random
import time

from .http import AntiBotDetected, FetchError, Fetcher, HostLimiter, Page, RobotsCache, host_of

log = logging.getLogger("utmn.render")


class JsFetcher:
    def __init__(self, http_cfg: dict, pw_cfg: dict, limiter: HostLimiter, robots: RobotsCache | None,
                 antibot_cfg: dict | None = None, source_delay: float | None = None):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "Playwright не установлен. Выполните: pip install playwright && "
                "python -m playwright install chromium") from e
        # «Статический» помощник — для задержек, robots и антибот-проверок
        self._static = Fetcher(http_cfg, limiter, robots, antibot_cfg, source_delay)
        self.stats = self._static.stats
        self.cfg = pw_cfg
        self.max_retries = int(http_cfg.get("max_retries", 3))
        self.backoff = float(http_cfg.get("backoff_base", 2.0))
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=bool(pw_cfg.get("headless", True)))
        self._ctx = self._browser.new_context(user_agent=http_cfg.get("user_agent"), locale="ru-RU")
        blocked = set(pw_cfg.get("block_resources", []))
        if blocked:
            self._ctx.route("**/*", lambda route: route.abort()
                            if route.request.resource_type in blocked else route.continue_())
        self._page = self._ctx.new_page()

    def get(self, url: str) -> Page:
        self._static.check_robots(url)
        host = host_of(url)
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._static.limiter.wait(host, self._static.delay_for(url))
            t0 = time.monotonic()
            try:
                resp = self._page.goto(url, wait_until=self.cfg.get("wait_until", "domcontentloaded"),
                                       timeout=int(self.cfg.get("timeout_ms", 30000)))
                html = self._page.content()
                status = resp.status if resp else 0
                self.stats["requests"] += 1
                self.stats["bytes"] += len(html)
                if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(self.backoff ** (attempt + 1) + random.uniform(0, 1))
                    continue
                if status >= 400:
                    self.stats["errors"] += 1
                    raise FetchError(url, "HTTP-ошибка (js)", status)
                page = Page(url=self._page.url, requested_url=url, status=status,
                            content=html.encode("utf-8"), headers={"content-type": "text/html; charset=utf-8"},
                            elapsed=time.monotonic() - t0)
                if page.url != url:
                    self._static.check_robots(page.url)
                self._static.check_antibot(page)
                return page
            except (FetchError, AntiBotDetected):
                raise
            except Exception as e:  # noqa: BLE001 — таймауты и ошибки браузера
                last = e
                if attempt < self.max_retries:
                    self.stats["retries"] += 1
                    time.sleep(self.backoff ** (attempt + 1))
                    continue
        self.stats["errors"] += 1
        raise FetchError(url, f"ошибка рендеринга: {last!r}")

    def close(self) -> None:
        for obj in (self._ctx, self._browser):
            try:
                obj.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        self._static.close()
