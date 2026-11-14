"""Извлечение статьи из HTML.

Порядок для каждого поля: CSS-селектор из sources.yaml → JSON-LD (NewsArticle) → meta-теги → эвристика.
Текст собирается по абзацам; лид = первый содержательный абзац текста.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

from .dates import date_from_url, parse_date

BLOCK_TAGS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "div", "section",
              "article", "figure", "figcaption", "ul", "ol", "table", "tr", "pre"]
JUNK_TAGS = ["script", "style", "noscript", "iframe", "svg", "button", "form", "template", "video",
             "audio", "picture", "img", "figcaption", "aside", "nav"]
ARTICLE_TYPES = {"NewsArticle", "Article", "ReportageNewsArticle", "BlogPosting", "AnalysisNewsArticle",
                 "OpinionNewsArticle", "BackgroundNewsArticle", "Report"}
CAPTION_RE = re.compile(r"^(фото|видео|иллюстрац|источник|коллаж|скриншот)\b", re.I)


@dataclass
class Extracted:
    title: str | None = None
    subtitle: str | None = None
    lead: str | None = None
    text: str = ""
    paragraphs: list[str] = field(default_factory=list)
    published_at: dt.datetime | None = None
    published_origin: str | None = None
    author: str | None = None
    body_method: str | None = None
    is_ad: bool = False


def clean_ws(s: str | None) -> str:
    if not s:
        return ""
    s = s.replace("\xa0", " ").replace("​", "").replace("­", "")
    return re.sub(r"\s+", " ", s).strip()


def _as_list(v: Any) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


# ---------------------------------------------------------------- JSON-LD
def iter_jsonld(soup: BeautifulSoup):
    for sc in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        raw = sc.string or sc.get_text() or ""
        try:
            data = json.loads(raw, strict=False)
        except json.JSONDecodeError:
            try:
                data = json.loads(re.sub(r"[\x00-\x1f]", " ", raw))
            except json.JSONDecodeError:
                continue
        stack = [data]
        while stack:
            it = stack.pop()
            if isinstance(it, list):
                stack.extend(it)
            elif isinstance(it, dict):
                if "@graph" in it:
                    stack.extend(_as_list(it["@graph"]))
                yield it


def find_ld_article(soup: BeautifulSoup) -> dict:
    for it in iter_jsonld(soup):
        types = set(_as_list(it.get("@type")))
        if types & ARTICLE_TYPES:
            return it
    return {}


def ld_author(a: Any) -> str | None:
    names = []
    for x in _as_list(a):
        if isinstance(x, str):
            names.append(x)
        elif isinstance(x, dict) and x.get("name"):
            names.append(str(x["name"]))
    names = [clean_ws(n) for n in names if clean_ws(n)]
    return ", ".join(dict.fromkeys(names)) or None


# ---------------------------------------------------------------- helpers
def _select_one(soup: BeautifulSoup, selectors: Any) -> Tag | None:
    for sel in _as_list(selectors):
        try:
            el = soup.select_one(sel)
        except Exception:  # noqa: BLE001 — некорректный селектор в конфиге
            el = None
        if el is not None:
            return el
    return None


def _meta(soup: BeautifulSoup, *names: str) -> str | None:
    for n in names:
        el = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n}) or \
            soup.find("meta", attrs={"itemprop": n})
        if el and el.get("content"):
            return clean_ws(el["content"])
    return None


def block_paragraphs(el: Tag) -> list[str]:
    """Текст элемента, разбитый на абзацы по блочным тегам и <br>."""
    for br in el.find_all("br"):
        br.replace_with(NavigableString("\n"))
    for b in el.find_all(BLOCK_TAGS):
        b.insert_before(NavigableString("\n"))
        b.insert_after(NavigableString("\n"))
    txt = el.get_text("")
    return [p for p in (clean_ws(x) for x in txt.split("\n")) if p]


def heuristic_body(soup: BeautifulSoup) -> Tag | None:
    best, best_score = None, 0
    for el in soup.find_all(["div", "article", "section", "main", "td"]):
        score = 0
        for p in el.find_all("p", recursive=False):
            t = p.get_text(" ", strip=True)
            if len(t) < 25:
                continue
            link_len = sum(len(a.get_text(strip=True)) for a in p.find_all("a"))
            if link_len > 0.6 * len(t):
                continue
            score += len(t)
        if score > best_score:
            best, best_score = el, score
    return best if best_score >= 200 else None


# ---------------------------------------------------------------- main
class Extractor:
    def __init__(self, source_cfg: dict, global_extract_cfg: dict):
        self.scfg = source_cfg
        self.x = source_cfg.get("extract", {}) or {}
        self.tz = source_cfg.get("timezone", "Asia/Yekaterinburg")
        self.source_name = source_cfg.get("name", "")
        bp = list(global_extract_cfg.get("boilerplate", [])) + list(self.x.get("boilerplate", []))
        self.boilerplate = [re.compile(p, re.I) for p in bp]
        self.tail_boilerplate = [re.compile(p, re.I) for p in global_extract_cfg.get("tail_boilerplate", [])]
        self.ad_markers = [re.compile(p, re.I | re.M) for p in global_extract_cfg.get("ad_markers", [])]
        self.generic_authors = {a.lower() for a in self.x.get("generic_authors", [])} | {self.source_name.lower()}
        self.author_strip = re.compile(self.x["author_strip_regex"]) if self.x.get("author_strip_regex") else None
        # удалить из абзацев служебный префикс (например, датлайн «МОСКВА, 9 ноя — РИА Новости.»)
        self.para_strip = re.compile(self.x["paragraph_strip_regex"]) if self.x.get("paragraph_strip_regex") else None

    def extract(self, html: bytes | str, url: str, ref: dt.datetime | None = None) -> Extracted:
        soup = BeautifulSoup(html, "lxml")
        ld = find_ld_article(soup)
        out = Extracted()

        # --- заголовок
        el = _select_one(soup, self.x.get("title_selector"))
        title = clean_ws(el.get_text(" ", strip=True)) if el else ""
        if not title:
            title = clean_ws(ld.get("headline")) or _meta(soup, "og:title", "twitter:title") or ""
        if not title:
            h1 = soup.find("h1")
            title = clean_ws(h1.get_text(" ", strip=True)) if h1 else ""
        if not title and soup.title:
            title = re.split(r"\s+[|—–-]\s+", clean_ws(soup.title.get_text()))[0]
        out.title = title or None

        # --- дата публикации
        out.published_at, out.published_origin = self._date(soup, ld, url, ref)

        # --- автор
        author = None
        el = _select_one(soup, self.x.get("author_selector"))
        if el:
            author = clean_ws(el.get_text(" ", strip=True))
        if not author:
            author = ld_author(ld.get("author")) or _meta(soup, "article:author", "author")
        if author and self.author_strip:
            author = clean_ws(self.author_strip.sub("", author))
        if author and (author.lower() in self.generic_authors or author.startswith("http")):
            author = None
        out.author = author or None

        # --- подзаголовок (анонс)
        el = _select_one(soup, self.x.get("subtitle_selector"))
        sub = clean_ws(el.get_text(" ", strip=True)) if el else ""
        if not sub and self.x.get("subtitle_from_meta", True):
            sub = _meta(soup, "og:description", "description") or ""
        out.subtitle = sub if sub and sub != out.title else None

        # --- текст
        for tag in soup(JUNK_TAGS):
            tag.decompose()
        paragraphs, method = self._body(soup, ld)
        raw_joined = "\n".join(paragraphs)
        out.is_ad = "erid=" in url.lower() or any(r.search(raw_joined) for r in self.ad_markers)
        paragraphs = self._clean_paragraphs(paragraphs, out.title, out.subtitle)
        out.paragraphs, out.body_method = paragraphs, method
        out.text = "\n\n".join(paragraphs)
        out.lead = next((p for p in paragraphs if len(p) >= 40 and not CAPTION_RE.match(p)),
                        paragraphs[0] if paragraphs else None)
        return out

    # ------------------------------------------------------------------
    def _date(self, soup, ld, url, ref) -> tuple[dt.datetime | None, str | None]:
        el = _select_one(soup, self.x.get("date_selector"))
        if el:
            v = el.get("datetime") or el.get("content") or el.get_text(" ", strip=True)
            d = parse_date(v, self.tz, ref)
            if d:
                return d, "selector"
        if ld.get("datePublished"):
            d = parse_date(str(ld["datePublished"]), self.tz, ref)
            if d:
                return d, "jsonld"
        v = _meta(soup, "article:published_time", "og:published_time", "datePublished", "pubdate",
                  "publish-date", "date")
        if v:
            d = parse_date(v, self.tz, ref)
            if d:
                return d, "meta"
        t = soup.find("time", attrs={"datetime": True})
        if t:
            d = parse_date(t["datetime"], self.tz, ref)
            if d:
                return d, "time"
                
        # --- НОВЫЙ БЛОК: Поиск даты в тексте ---
        text_regex = self.x.get("date_from_text_regex")
        if text_regex:
            # Ищем по всему видимому тексту страницы (первые 3000 символов)
            main_text = soup.get_text(" ", strip=True)[:3000].replace('\xa0', ' ')
            m = re.search(text_regex, main_text, re.I)
            if m:
                # Берем всю найденную строку (group(0)), а не только группы
                date_str = m.group(0) 
                d = parse_date(date_str, self.tz, ref)
                if d:
                    return d, "text_regex"
        # ----------------------------------------

        ud = date_from_url(url, self.x.get("url_date_regex"))
        if ud:
            return dt.datetime.combine(ud, dt.time(), ref.tzinfo if ref else None), "url"
        return None, None

    def _body(self, soup, ld) -> tuple[list[str], str | None]:
        strategy = self.x.get("body_strategy", ["selector", "heuristic", "jsonld"])
        for st in strategy:
            if st == "selector" and self.x.get("body_selector"):
                el = _select_one(soup, self.x["body_selector"])
                if el is not None:
                    for sel in _as_list(self.x.get("remove_selectors")):
                        for r in el.select(sel):
                            r.decompose()
                    ps = block_paragraphs(el)
                    # ДОБАВЛЕНО: проверяем, что текст не просто пустой, а содержит хотя бы 200 символов
                    if sum(map(len, ps)) >= 200:
                        return ps, "selector"
            elif st == "jsonld":
                body = ld.get("articleBody")
                if isinstance(body, str) and len(body) >= 200:
                    body = BeautifulSoup(body, "lxml").get_text("\n") if "<" in body else body
                    ps = [clean_ws(p) for p in body.split("\n")]
                    # ДОБАВЛЕНО: проверяем длину
                    valid_ps = [p for p in ps if p]
                    if sum(map(len, valid_ps)) >= 200:
                        return valid_ps, "jsonld"
            elif st == "heuristic":
                el = heuristic_body(soup)
                if el is not None:
                    ps = block_paragraphs(el)
                    # ДОБАВЛЕНО: проверяем длину
                    if sum(map(len, ps)) >= 200:
                        return ps, "heuristic"
        return [], None

    def _clean_paragraphs(self, paragraphs: list[str], title: str | None, subtitle: str | None) -> list[str]:
        out: list[str] = []
        for p in paragraphs:
            if self.para_strip:
                p = self.para_strip.sub("", p).strip()
                if not p:
                    continue
            if len(p) < 300 and any(r.search(p) for r in self.boilerplate):
                continue
            if p == title or p == subtitle:
                continue
            if out and out[-1] == p:
                continue
            out.append(p)
        while len(out) > 1 and len(out[-1]) < 300 and any(r.search(out[-1]) for r in self.tail_boilerplate):
            out.pop()
        return out
