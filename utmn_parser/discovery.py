"""Обход архива источника за период: формирует список кандидатов (URL + подсказка даты).

Методы (discovery.method в sources.yaml):
  listing       — лента с пагинацией (?PAGEN_1=N, ?page=N), листаем, пока даты не уйдут за начало периода
  date_archive  — архив по дням (/ГГГГ/ММ/ДД/?page=N)
  sitemap       — sitemap / sitemapindex (шаблоны {yyyy} {mm} разворачиваются по периоду)
  pages         — фиксированный список страниц-лент
  rss           — RSS/Atom-ленты
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import logging
import re
import random
from collections import Counter
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .config import Period
from .dates import date_from_url, parse_date, parse_iso, zone
from .http import AntiBotDetected, FetchError, RobotsDisallowed

log = logging.getLogger("utmn.discovery")


@dataclass
class Candidate:
    url: str
    date_hint: dt.date | None = None
    title_hint: str | None = None
    via: str = ""


def fill(template: str, **kw: Any) -> str:
    """Подстановка {yyyy} {mm} ... без str.format (чтобы не ломать {4} в регулярках)."""
    for k, v in kw.items():
        template = template.replace("{" + k + "}", str(v))
    return template


def normalize_url(url: str, strip_query: bool = False, canonical_host: str | None = None) -> str:
    p = urlsplit(url.strip())
    netloc = p.netloc
    if canonical_host and netloc.lower().removeprefix("www.") == canonical_host.lower().removeprefix("www."):
        netloc = canonical_host
    scheme = "https" if canonical_host else p.scheme
    query = "" if strip_query else p.query
    return urlunsplit((scheme, netloc, p.path, query, ""))


class Discovery:
    def __init__(self, source_id: str, cfg: dict, fetcher, period: Period, tz: str):
        self.sid, self.cfg, self.fetcher, self.period, self.tz = source_id, cfg, fetcher, period, tz
        self.log = logging.getLogger(f"utmn.discovery.{source_id}")
        self.stats: Counter = Counter()
        self.strip_query = bool(cfg.get("strip_query", False))
        self.canonical_host = cfg.get("canonical_host")
        self.url_re = re.compile(cfg["article_url_regex"]) if cfg.get("article_url_regex") else None
        self.exclude_re = re.compile(cfg["exclude_url_regex"]) if cfg.get("exclude_url_regex") else None

    def candidates(self) -> Iterator[Candidate]:  # pragma: no cover
        raise NotImplementedError

    # ---- helpers --------------------------------------------------------
    def fetch(self, url: str):
        """Загрузить служебную страницу (ленту/карту сайта). None — при ошибке."""
        try:
            page = self.fetcher.get(url)
            self.stats["pages"] += 1
            return page
        except AntiBotDetected:
            raise
        except RobotsDisallowed as e:
            self.stats["pages_robots_blocked"] += 1
            self.log.warning("служебная страница запрещена robots.txt: %s", e.url)
        except FetchError as e:
            self.stats["page_errors"] += 1
            self.log.warning("ошибка загрузки служебной страницы: %s", e)
        return None

    def norm(self, url: str) -> str:
        return normalize_url(url, self.strip_query, self.canonical_host)

    def accept(self, url: str, url_re: re.Pattern | None = None) -> bool:
        rx = url_re or self.url_re
        if rx and not rx.search(url):
            return False
        if self.exclude_re and self.exclude_re.search(url):
            self.stats["excluded_by_url"] += 1
            return False
        return True

    def links(self, page, url_re: re.Pattern | None = None) -> list[tuple[str, str]]:
        soup = BeautifulSoup(page.content, "lxml")
        out, seen = [], set()
        for a in soup.find_all("a", href=True):
            nu = self.norm(urljoin(page.url, a["href"]))
            if nu in seen or not self.accept(nu, url_re):
                continue
            seen.add(nu)
            out.append((nu, a.get("title") or a.get_text(" ", strip=True)))
        return out


class ListingDiscovery(Discovery):
    """Лента с пагинацией. Несколько лент (главная + рубрики) — через roots:
    у сайтов с HTML-кэшем отдельные страницы ленты бывают устаревшими, и объединение лент
    закрывает пробелы."""

    def candidates(self) -> Iterator[Candidate]:
        c = self.cfg
        roots = c.get("roots") or [{"first_page_url": c.get("first_page_url"), "url_template": c["url_template"]}]
        seen: set[str] = set()
        for root in roots:
            yield from self._walk_root({**c, **root}, seen)

    def _walk_root(self, c: dict, seen: set[str]) -> Iterator[Candidate]:
        urls: list[str] = []
        if c.get("first_page_url"):
            urls.append(c["first_page_url"])
        start = int(c.get("start_page", 2 if urls else 1))
        max_pages = int(c.get("max_pages", 200))
        stop_after = int(c.get("stop_after_old_pages", 2))
        stop_on_no_new = bool(c.get("stop_on_no_new", True))
        old_streak, errors = 0, 0
        ref = dt.datetime.now(zone(self.tz))

        def page_urls():
            yield from urls
            for p in range(start, start + max_pages):
                yield fill(c["url_template"], page=p)

        for url in page_urls():
            page = self.fetch(url)
            if page is None:
                errors += 1
                if errors >= 3:
                    self.log.warning("3 ошибки подряд на страницах ленты — остановка обхода")
                    break
                continue
            errors = 0
            items = self._items(page, ref, c)
            if not items:
                self.log.info("пустая страница ленты %s — конец", url)
                break
            new = 0
            dated = []
            for u, d, t in items:
                if d:
                    dated.append(d)
                if u in seen:
                    continue
                seen.add(u)
                new += 1
                yield Candidate(u, d, t, via=url)
            if dated and c.get("rolling_year_inference", False):
                # для лент, где у старых дат не пишут год: «тянем» опорную дату вниз по ленте
                # (не включать для сайтов с HTML-кэшем — устаревшие страницы ломают порядок дат)
                ref = dt.datetime.combine(min(dated) + dt.timedelta(days=1), dt.time(), zone(self.tz))
            if new == 0:
                self.stats["listing_pages_without_new"] += 1
                if stop_on_no_new:
                    self.log.info("на странице %s нет новых ссылок — конец", url)
                    break
            if dated:
                old_share = sum(d < self.period.start for d in dated) / len(dated)
                old_streak = old_streak + 1 if old_share >= 0.8 else 0
                if old_streak >= stop_after:
                    self.log.info("лента ушла за начало периода (%s) — стоп на %s", self.period.start, url)
                    break

    def _items(self, page, ref: dt.datetime, c: dict | None = None) -> list[tuple[str, dt.date | None, str | None]]:
        c = c or self.cfg
        url_date_re = c.get("url_date_regex")
        if not c.get("item_selector"):
            return [(u, date_from_url(u, url_date_re), t) for u, t in self.links(page)]
        soup = BeautifulSoup(page.content, "lxml")
        out = []
        for it in soup.select(c["item_selector"]):
            a = it.select_one(c["link_selector"]) if c.get("link_selector") else (
                it if it.name == "a" else it.find("a", href=True))
            if not a or not a.get("href"):
                continue
            u = self.norm(urljoin(page.url, a["href"]))
            if not self.accept(u):
                continue
            d = None
            if c.get("date_selector"):
                de = it.select_one(c["date_selector"])
                if de:
                    pd = parse_date(de.get("datetime") or de.get_text(" ", strip=True), self.tz, ref)
                    d = pd.date() if pd else None
            d = d or date_from_url(u, url_date_re)
            out.append((u, d, a.get("title") or a.get_text(" ", strip=True)[:300]))
        return out


class DateArchiveDiscovery(Discovery):
    def candidates(self) -> Iterator[Candidate]:
        c = self.cfg
        start = int(c.get("start_page", 1))
        max_pp = int(c.get("max_pages_per_day", 5))
        seen: set[str] = set()
        for day in self.period.days(newest_first=True):
            kw = dict(yyyy=f"{day.year:04d}", mm=f"{day.month:02d}", dd=f"{day.day:02d}",
                      m=day.month, d=day.day)
            day_re = re.compile(fill(c["article_url_regex"], **kw)) if c.get("article_url_regex") else None
            for p in range(start, start + max_pp):
                url = fill(c["url_template"], page=p, **kw)
                page = self.fetch(url)
                if page is None:
                    break
                new = [(u, t) for u, t in self.links(page, day_re) if u not in seen]
                if not new:
                    break
                for u, t in new:
                    seen.add(u)
                    yield Candidate(u, day, t, via=url)


_URL_BLOCK = re.compile(r"<url>(.*?)</url>", re.S | re.I)
_SM_BLOCK = re.compile(r"<sitemap>(.*?)</sitemap>", re.S | re.I)


def _tag(block: str, name: str) -> str | None:
    m = re.search(rf"<{name}[^>]*>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{name}>", block, re.S | re.I)
    return htmllib.unescape(m.group(1).strip()) if m else None


class SitemapDiscovery(Discovery):
    def candidates(self) -> Iterator[Candidate]:
        c = self.cfg
        order = c.get("date_hint_from", ["url", "news", "lastmod"])
        if isinstance(order, str):
            order = [order]
        self._order = order
        self._seen: set[str] = set()
        urls: list[str] = []
        for tmpl in c.get("sitemaps", []):
            # от новых к старым: при прерывании первыми собраны свежие месяцы
            if "{mm}" in tmpl or "{m}" in tmpl:
                for y, m in reversed(self.period.months()):
                    urls.append(fill(tmpl, yyyy=f"{y:04d}", mm=f"{m:02d}", m=m))
            elif "{yyyy}" in tmpl:
                for y in reversed(self.period.years()):
                    urls.append(fill(tmpl, yyyy=f"{y:04d}"))
            else:
                urls.append(tmpl)
        for u in dict.fromkeys(urls):
            yield from self._walk(u, 0)

    def _walk(self, url: str, depth: int) -> Iterator[Candidate]:
        page = self.fetch(url)
        if page is None:
            return
        text = page.text
        if re.search(r"<sitemapindex", text[:5000], re.I):
            child_re = re.compile(self.cfg["child_sitemap_regex"]) if self.cfg.get("child_sitemap_regex") else None
            for block in _SM_BLOCK.findall(text):
                loc = _tag(block, "loc")
                if not loc or (child_re and not child_re.search(loc)):
                    continue
                # карты сайта с диапазоном дат в URL (?date_start=ГГГГММДД&date_end=ГГГГММДД)
                c_start = date_from_url(loc, self.cfg.get("child_start_regex"))
                c_end = date_from_url(loc, self.cfg.get("child_end_regex"))
                if (c_end and c_end < self.period.start) or (c_start and c_start > self.period.end):
                    self.stats["child_sitemaps_outside_period"] += 1
                    continue
                lm = parse_iso(_tag(block, "lastmod") or "", self.tz)
                if lm and lm.date() < self.period.start - dt.timedelta(days=2):
                    self.stats["child_sitemaps_skipped_old"] += 1
                    continue
                if depth < 3:
                    yield from self._walk(loc, depth + 1)
            return
        url_date_re = self.cfg.get("url_date_regex")
        for block in _URL_BLOCK.findall(text):
            loc = _tag(block, "loc")
            if not loc:
                continue
            nu = self.norm(loc)
            if nu in self._seen or not self.accept(loc):
                continue
            self._seen.add(nu)
            hints = {
                "url": date_from_url(loc, url_date_re),
                "news": (parse_iso(_tag(block, "news:publication_date") or "", self.tz) or None),
                "lastmod": (parse_iso(_tag(block, "lastmod") or "", self.tz) or None),
            }
            hint = None
            for k in self._order:
                v = hints.get(k)
                if v:
                    hint = v.date() if isinstance(v, dt.datetime) else v
                    break
            yield Candidate(nu, hint, _tag(block, "news:title"), via=url)


class PagesDiscovery(Discovery):
    def candidates(self) -> Iterator[Candidate]:
        url_date_re = self.cfg.get("url_date_regex")
        seen: set[str] = set()
        for url in self.cfg.get("pages", []):
            page = self.fetch(url)
            if page is None:
                continue
            for u, t in self.links(page):
                if u in seen:
                    continue
                seen.add(u)
                yield Candidate(u, date_from_url(u, url_date_re), t, via=url)


class RSSDiscovery(Discovery):
    def candidates(self) -> Iterator[Candidate]:
        seen: set[str] = set()
        for url in self.cfg.get("feeds", []):
            page = self.fetch(url)
            if page is None:
                continue
            for block in re.findall(r"<item[\s>](.*?)</item>", page.text, re.S | re.I):
                link = _tag(block, "link")
                if not link or not self.accept(link):
                    continue
                nu = self.norm(link)
                if nu in seen:
                    continue
                seen.add(nu)
                d = None
                pub = _tag(block, "pubDate")
                if pub:
                    try:
                        d = parsedate_to_datetime(pub).astimezone(zone(self.tz)).date()
                    except (TypeError, ValueError):
                        d = None
                yield Candidate(nu, d, _tag(block, "title"), via=url)


class MultiDiscovery(Discovery):
    """Несколько способов обхода для одного источника (parts: [{method: ..., ...}, ...]).
    Дубли URL между частями отсекаются в пайплайне."""

    def candidates(self) -> Iterator[Candidate]:
        for i, part in enumerate(self.cfg.get("parts", [])):
            cls = METHODS[part["method"]]
            d = cls(self.sid, part, self.fetcher, self.period, self.tz)
            try:
                yield from d.candidates()
            finally:
                for k, v in d.stats.items():
                    self.stats[f"{part['method']}{i}_{k}"] += v

class ScrollDiscovery(Discovery):
    """Обход страниц с бесконечной прокруткой (infinite scroll) через Playwright."""
    
    def candidates(self) -> Iterator[Candidate]:
        # Этот метод будет использовать fetcher, который передан в Discovery.
        # Для работы ему нужен JsFetcher (Playwright).
        from .render import JsFetcher
        
        if not isinstance(self.fetcher, JsFetcher):
            self.log.warning("ScrollDiscovery требует JsFetcher. Проверьте render: js в конфиге.")
            return
            
        url = self.cfg.get("first_page_url")
        if not url:
            return
            
        # Открываем страницу в браузере
        page = self.fetcher.get(url)
        
        # Нам нужен доступ к внутренней странице Playwright, чтобы скроллить
        # (JsFetcher должен предоставлять доступ к self._page)
        pw_page = self.fetcher._page
        
        seen_urls = set()
        scroll_attempts = 0
        max_scrolls = self.cfg.get("max_scrolls", 50)
        
        # Получаем начальное количество статей на странице
        # (используем селектор, который вы нашли для ленты, например, article.ItemOfListStandard)
        item_selector = self.cfg.get("item_selector", "article.ItemOfListStandard")
        
        while scroll_attempts < max_scrolls:
            # Собираем ссылки, которые уже есть на странице
            soup = BeautifulSoup(pw_page.content(), "lxml")
            
            new_found = 0
            for a in soup.find_all("a", href=True):
                link = urljoin(url, a["href"])
                if self.accept(link) and link not in seen_urls:
                    seen_urls.add(link)
                    new_found += 1
                    yield Candidate(link, None, a.get_text(strip=True), via="scroll")
            
            # Запоминаем текущее количество элементов (статей) на странице
            try:
                current_count = pw_page.locator(item_selector).count()
            except Exception:
                current_count = 0

            # Имитируем человеческий скролл: несколько небольших движений с паузами
            # --- ПЛАВНЫЙ ЧЕЛОВЕЧЕСКИЙ СКРОЛЛ ---
            self.log.info("Скролл %d: начинаем плавную прокрутку...", scroll_attempts + 1)
            
            # Получаем текущую высоту страницы и позицию
            last_height = pw_page.evaluate("document.body.scrollHeight")
            current_pos = pw_page.evaluate("window.pageYOffset")
            
            # Скроллим частями по 100-200 пикселей с рандомными паузами
            while current_pos < last_height - 500:
                # Делаем шаг вниз
                step = random.randint(100, 200)
                pw_page.evaluate(f"window.scrollBy(0, {step})")
                current_pos += step
                
                # Рандомная пауза (имитация чтения или залипания на картинке)
                pause = random.uniform(0.1, 0.4)
                pw_page.wait_for_timeout(int(pause * 1000))
                
                # Иногда делаем длинную паузу (как будто человек отвлекся)
                if random.random() < 0.1: 
                    pw_page.wait_for_timeout(random.randint(1000, 2500))
            
            # Докручиваем до самого низа
            pw_page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            
            # Ждем подгрузки (до 7 секунд), проверяя, увеличилось ли количество статей
            try:
                pw_page.wait_for_function(
                    f"document.querySelectorAll('{item_selector}').length > {current_count}",
                    timeout=7000
                )
                self.log.info("Скролл %d: новые статьи подгрузились", scroll_attempts + 1)
            except Exception:
                self.log.info("Скролл %d: новые статьи не появились", scroll_attempts + 1)
                self.stats["empty_scrolls"] = self.stats.get("empty_scrolls", 0) + 1
                if self.stats["empty_scrolls"] >= 2:
                    self.log.info("Два скролла подряд без новых статей — останавливаемся.")
                    break
            else:
                self.stats["empty_scrolls"] = 0

class RgApiDiscovery(Discovery):
    """Обход rg.ru через внутренний API (обходит защиту от ботов)."""
    
    def candidates(self) -> Iterator[Candidate]:
        from .rg_api import RgApiFetcher
        
        # Инициализируем наш API-клиент
        api = RgApiFetcher()
        
        # Получаем статьи через API (он сам листает страницы)
        articles = api.get_all_articles(max_pages=self.cfg.get("max_pages", 150))
        
        for art in articles:
            # Преобразуем Unix timestamp в дату (если нужно)
            # Но лучше оставить как есть, парсер сам разберется при извлечении текста
            yield Candidate(
                url=art["url"],
                date_hint=None, # Дату возьмем со страницы статьи
                title_hint=art["title"],
                via="rg_api"
            )

METHODS = {
    "listing": ListingDiscovery,
    "date_archive": DateArchiveDiscovery,
    "sitemap": SitemapDiscovery,
    "pages": PagesDiscovery,
    "rss": RSSDiscovery,
    "multi": MultiDiscovery,
    "scroll": ScrollDiscovery,
    "rg_api": RgApiDiscovery,
}


def make_discovery(source_id: str, source_cfg: dict, fetcher, period: Period) -> Discovery:
    dcfg = source_cfg.get("discovery", {})
    method = dcfg.get("method")
    if method not in METHODS:
        raise ValueError(f"{source_id}: неизвестный метод обхода {method!r}")
    return METHODS[method](source_id, dcfg, fetcher, period, source_cfg.get("timezone", "Asia/Yekaterinburg"))
