"""JS-рендеринг разрешённых страниц через Playwright."""
from __future__ import annotations

import random
import time
from contextlib import ExitStack

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from .http import RETRY_STATUSES, FetchError, Fetcher, HostLimiter, Page, RobotsCache, host_of


class JsFetcher:
    def __init__(self, http_cfg: dict, pw_cfg: dict, limiter: HostLimiter, robots: RobotsCache | None,
                 antibot_cfg: dict | None = None, source_delay: float | None = None):
        self._static = Fetcher(http_cfg, limiter, robots, antibot_cfg, source_delay)
        self.stats = self._static.stats
        self.cfg = pw_cfg
        self._resources = ExitStack()
        self._resources.callback(self._static.close)
        self._page = None

    def _open_page(self):
        with ExitStack() as resources:
            playwright = resources.enter_context(sync_playwright())
            browser = playwright.chromium.launch(headless=self.cfg.get("headless", True))
            resources.callback(browser.close)
            context = browser.new_context(user_agent=self._static.session.headers["User-Agent"])
            resources.callback(context.close)
            blocked = set(self.cfg.get("block_resources", []))
            if blocked:
                def handle_resource(route):
                    if route.request.resource_type in blocked:
                        route.abort()
                    else:
                        route.continue_()
                context.route("**/*", handle_resource)

            page = context.new_page()
            self._resources.callback(resources.pop_all().close)
            return page

    def get(self, url: str) -> Page:
        self._static.check_robots(url)
        if self._page is None:
            self._page = self._open_page()

        host = host_of(url)
        last_error = None
        for attempt in range(self._static.max_retries + 1):
            self._static.limiter.wait(host, self._static.delay_for(url))
            started = time.monotonic()
            self.stats["requests"] += 1
            retry_after = ""
            try:
                response = self._page.goto(url, wait_until=self.cfg.get("wait_until", "domcontentloaded"),
                                           timeout=self.cfg.get("timeout_ms", 30000))
                content = self._page.content().encode("utf-8")
            except PlaywrightError as exc:
                last_error = FetchError(url, f"ошибка рендеринга: {exc}")
            else:
                status = response.status if response else 0
                self.stats["bytes"] += len(content)
                page = Page(url=self._page.url, requested_url=url, status=status, content=content,
                            headers={"content-type": "text/html; charset=utf-8"},
                            elapsed=time.monotonic() - started)
                if page.url != url:
                    self._static.check_robots(page.url)
                self._static.check_antibot(page)
                if status < 400:
                    return page
                last_error = FetchError(url, "HTTP-ошибка (js)", status)
                if status not in RETRY_STATUSES:
                    break
                retry_after = response.headers.get("retry-after", "")
            finally:
                self.stats["net_time"] += time.monotonic() - started

            if attempt < self._static.max_retries:
                self.stats["retries"] += 1
                wait = self._static.backoff ** (attempt + 1) + random.uniform(0, 1)
                if retry_after.isdigit():
                    wait = max(wait, min(float(retry_after), 120.0))
                time.sleep(wait)

        self.stats["errors"] += 1
        raise last_error

    def close(self) -> None:
        self._resources.close()
