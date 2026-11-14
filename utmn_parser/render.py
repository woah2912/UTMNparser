"""JS-рендеринг через Playwright с использованием stealth-режима и обходом Cloudflare."""
from __future__ import annotations

import logging
import random
import time

from playwright.sync_api import sync_playwright
try:
    from playwright_stealth import stealth_sync
except ImportError:
    # Для новых версий playwright-stealth (>=2.0)
    from playwright_stealth import Stealth
    def stealth_sync(page):
        Stealth().use_sync(page)

from .http import AntiBotDetected, FetchError, Fetcher, HostLimiter, Page, RobotsCache, host_of

log = logging.getLogger("utmn.render")


class JsFetcher:
    def __init__(self, http_cfg: dict, pw_cfg: dict, limiter: HostLimiter, robots: RobotsCache | None,
                 antibot_cfg: dict | None = None, source_delay: float | None = None):
        self._static = Fetcher(http_cfg, limiter, robots, antibot_cfg, source_delay)
        self.stats = self._static.stats
        self.cfg = pw_cfg
        self.max_retries = int(http_cfg.get("max_retries", 3))
        self.backoff = float(http_cfg.get("backoff_base", 2.0))
        
        self._pw = sync_playwright().start()
        
        # ВАЖНО: отключаем флаг автоматизации
        self._browser = self._pw.chromium.launch(
            headless=bool(pw_cfg.get("headless", True)),
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-web-security",
                "--disable-features=IsolateOrigins,site-per-process"
            ]
        )
        
        # Создаем реалистичный контекст (язык, таймзона, экран, User-Agent)
        import os
        import pathlib
        
        # Создаем папку для профиля (чтобы сохранялись куки и кэш)
        user_data_dir = pathlib.Path("data/browser_profile").absolute()
        user_data_dir.mkdir(parents=True, exist_ok=True)

        # Закрываем старый браузер, если он был запущен
        if hasattr(self, '_browser'):
            self._browser.close()

        # Запускаем браузер с постоянным профилем
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(user_data_dir),
            headless=bool(pw_cfg.get("headless", False)), # Рекомендую False для первого запуска
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            locale="ru-RU",
            timezone_id="Asia/Yekaterinburg",
            viewport={"width": 1920, "height": 1080},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage"
            ]
        )
        
        # Блокируем тяжелые ресурсы
        blocked = set(pw_cfg.get("block_resources", ["image", "media", "font"]))
        if blocked:
            self._ctx.route("**/*", lambda route: route.abort()
                            if route.request.resource_type in blocked else route.continue_())
                            
        # Берем первую страницу из контекста
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        
        # ПРИМЕНЯЕМ STEALTH
        stealth_sync(self._page)
        
        # Блокируем тяжелые ресурсы (картинки, шрифты), чтобы ускорить загрузку
        blocked = set(pw_cfg.get("block_resources", ["image", "media", "font"]))
        if blocked:
            self._ctx.route("**/*", lambda route: route.abort()
                            if route.request.resource_type in blocked else route.continue_())
                            
        self._page = self._ctx.new_page()
        
        # ПРИМЕНЯЕМ STEALTH
        stealth_sync(self._page)

    def get(self, url: str) -> Page:
        self._static.check_robots(url)
        host = host_of(url)
        last: Exception | None = None
        
        for attempt in range(self.max_retries + 1):
            self._static.limiter.wait(host, self._static.delay_for(url))
            t0 = time.monotonic()
            
            try:
                # Ждем загрузки DOM
                resp = self._page.goto(url, wait_until="domcontentloaded",
                                       timeout=int(self.cfg.get("timeout_ms", 45000)))
                
                # Имитируем поведение человека (движение мыши)
                self._page.mouse.move(random.randint(100, 500), random.randint(100, 500))
                self._page.wait_for_timeout(random.randint(1000, 2000))
                
                # Ждем до 15 секунд, чтобы Cloudflare пропустил нас
                # Если на странице есть Cloudflare, он обычно меняет title на "Just a moment..."
                try:
                    self._page.wait_for_function(
                        "document.title !== 'Just a moment...' && !document.querySelector('#challenge-form')",
                        timeout=15000
                    )
                except Exception:
                    log.warning("Не дождались прохождения Cloudflare на %s", url)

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
                    
                # Если после всех ожиданий всё еще видим антибот — значит не пробили
                self._static.check_antibot(page)
                return page
                
            except (FetchError, AntiBotDetected):
                raise
            except Exception as e:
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
            except Exception:
                pass
        try:
            self._pw.stop()
        except Exception:
            pass
        self._static.close()