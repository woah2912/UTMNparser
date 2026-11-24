"""Оркестрация: сбор по источникам (crawl) и сборка датасета (build)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, Period
from .config_schema import DiscoverySettings
from .dates import parse_iso, to_iso, zone
from .dedup import assign_duplicates
from .discovery import make_discovery, normalize_url
from .extract import Extractor
from .http import AntiBotDetected, FetchError, Fetcher, HostLimiter, RobotsCache, RobotsDisallowed
from .labeling import WeakLabeler, mention_context
from .relevance import RelevanceMatcher
from .storage import JsonlAppender, VisitedState, read_jsonl, write_jsonl_atomic
from .locking import exclusive
from .database import Database, database_path

log = logging.getLogger("utmn.pipeline")

RECORD_KEYS = [
    "id", "url", "source", "source_name", "source_priority", "title", "subtitle", "lead", "text",
    "text_len", "published_at", "published_at_origin", "author", "collected_at", "is_ad",
    "matched_keywords", "matched_fragments", "relevance_score", "mention_prominence", "mention_count",
    "topic_candidates", "topic_candidates_scores", "sentiment_candidate", "sentiment_candidate_score",
    "sentiment_candidate_hits", "sentiment", "topic", "topic_primary",
    "text_hash", "dup_group", "dup_group_size", "is_dup_canonical", "similar_articles", "parser_version",
]


def article_id(source: str, url: str) -> str:
    return f"{source}-{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"


class Shared:
    """Общие для всех потоков объекты: лимитер хостов и кэш robots.txt."""

    def __init__(self, cfg: Config):
        h = cfg.http
        self.limiter = HostLimiter()
        self.robots = RobotsCache(h.get("user_agent", "UTMNMediaBot"), h.get("robots_agent", "UTMNMediaBot"),
                                  self.limiter, timeout=float(h.get("timeout", 30)),
                                  delay=float(h.get("default_delay", 1.5)))


def make_fetcher(cfg: Config, shared: Shared, scfg: dict, js: bool):
    delay = scfg.get("min_delay")
    if js:
        from .render import JsFetcher
        return JsFetcher(cfg.http, cfg.playwright, shared.limiter, shared.robots, cfg.antibot, delay)
    return Fetcher(cfg.http, shared.limiter, shared.robots, cfg.antibot, delay)


# ====================================================================== crawl
class SourceRunner:
    def __init__(self, sid: str, cfg: Config, shared: Shared, period: Period, matcher: RelevanceMatcher,
                 limit: int | None = None, refresh: bool = False):
        self.sid, self.cfg, self.shared, self.period = sid, cfg, shared, period
        self.scfg = cfg.sources[sid]
        self.matcher, self.limit, self.refresh = matcher, limit, refresh
        self.tz = self.scfg.get("timezone", cfg.timezone)
        self.log = logging.getLogger(f"utmn.{sid}")
        self.stats: Counter = Counter()
        self.days: Counter = Counter()  # покрытие: статей-кандидатов по дням периода
        self.info: dict[str, Any] = {"source": sid, "name": self.scfg.get("name", sid), "period": str(period),
                                     "period_from": period.start.isoformat(), "period_to": period.end.isoformat(),
                                     "status": "ok", "ai_optout_agents": []}

    def run(self) -> dict:
        t0 = time.monotonic()
        self.info["started_at"] = to_iso(dt.datetime.now(zone(self.tz)))
        try:
            self._run()
        except Exception as e:  # noqa: BLE001 — источник не должен ронять весь запуск
            self.info["status"] = "error"
            self.info["error"] = repr(e)
            self.log.exception("источник %s упал: %s", self.sid, e)
        elapsed = time.monotonic() - t0
        self.info.update({
            "finished_at": to_iso(dt.datetime.now(zone(self.tz))),
            "elapsed_sec": round(elapsed, 1),
            "sec_per_fetched_article": round(elapsed / self.stats["fetched"], 2) if self.stats["fetched"] else None,
            "stats": dict(self.stats),
            "coverage_by_day": dict(sorted(self.days.items())),
            "days_without_articles": [d.isoformat() for d in self.period.days(newest_first=False)
                                      if self.days and d.isoformat() not in self.days],
        })
        state = self.cfg.path("state_dir") / f"{self.sid}_last_run.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(self.info, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log.info("готово: %s за %.1f мин — %s", self.info["status"], elapsed / 60,
                      {k: self.stats[k] for k in ("fetched", "relevant", "irrelevant", "errors")})
        return self.info

    def _run(self) -> None:
        cfg, scfg = self.cfg, self.scfg
        try:
            DiscoverySettings.model_validate(scfg.get("discovery", {})).validate_entries(scfg.get("render", "static"))
        except ValueError as e:
            self.info.update(status="invalid_config", error=str(e))
            self.log.error("%s", e)
            return
        base = scfg["base_url"]
        robots = self.shared.robots
        rentry = robots.entry(base)
        self.info["robots"] = {"status": rentry.status, "mode": rentry.mode, "note": rentry.note}
        optout = robots.ai_optout(base, cfg.robots.get("ai_optout_agents", []))
        self.info["ai_optout_agents"] = optout
        if optout:
            policy = cfg.robots.get("ai_optout_policy", "skip")
            if scfg.get("ai_optout_override"):
                # точечное решение пользователя для конкретного источника (см. ai_optout_override_note)
                self.info["ai_optout_override"] = scfg.get("ai_optout_override_note", True)
                policy = "warn"
            if policy == "skip":
                self.info["status"] = "skipped_ai_optout"
                self.log.warning("robots.txt запрещает AI-краулеры %s — источник пропущен (ai_optout_policy: skip)",
                                 optout)
                return
            self.log.warning("robots.txt запрещает AI-краулеры %s — обход по ai_optout_policy: %s", optout, policy)
        if not robots.allowed(base):
            self.info["status"] = "blocked_robots"
            self.log.warning("robots.txt запрещает обход сайта для нашего User-Agent — источник пропущен")
            return

        js = scfg.get("render") == "js"
        fetcher = make_fetcher(cfg, self.shared, scfg, js)
        # карты сайта / RSS всегда статикой; ленты и статьи — по render
        static = fetcher if not js else make_fetcher(cfg, self.shared, scfg, False)
        method = scfg.get("discovery", {}).get("method")
        disc_fetcher = static if method in ("sitemap", "rss") else fetcher
        try:
            self._crawl(fetcher, disc_fetcher)
        finally:
            for f in {id(fetcher): fetcher, id(static): static}.values():
                for k, v in f.stats.items():
                    self.stats[f"http_{k}"] += round(v, 2) if isinstance(v, float) else v
                f.close()

    def _crawl(self, fetcher, disc_fetcher) -> None:
        cfg, scfg, period = self.cfg, self.scfg, self.period
        extractor = Extractor(scfg, cfg.extract)
        min_len = int(cfg.extract.get("min_text_len", 200))
        visited = VisitedState(cfg.path("state_dir") / f"{self.sid}_visited.jsonl")
        raw = JsonlAppender(cfg.path("raw_dir") / f"{self.sid}.jsonl")
        discovery = make_discovery(self.sid, scfg, disc_fetcher, period)
        xcfg = scfg.get("extract", {})
        strip_q = bool(xcfg.get("strip_query", False))
        canon = xcfg.get("canonical_host")
        max_err = int(cfg.http.get("max_consecutive_errors", 15))
        consecutive_err = 0
        seen: set[str] = set()
        z = zone(self.tz)
        try:
            for cand in discovery.candidates():
                url = normalize_url(cand.url, strip_q, canon)
                if url in seen:
                    continue
                seen.add(url)
                self.stats["discovered"] += 1
                if cand.date_hint and not period.contains(cand.date_hint, margin_days=1):
                    self.stats["skipped_by_date_hint"] += 1
                    continue
                self.stats["candidates_in_window"] += 1
                if cand.date_hint and period.contains(cand.date_hint):
                    self.days[cand.date_hint.isoformat()] += 1
                prev = visited.get(url)
                if prev and not self.refresh and prev["status"] in VisitedState.FINAL:
                    pub = parse_iso(prev.get("published") or "", self.tz)
                    if not cand.date_hint and pub and period.contains(pub):
                        self.days[pub.date().isoformat()] += 1
                    stale_window = prev["status"] == "out_of_window" and pub and period.contains(pub)
                    if not stale_window:
                        st = prev["status"]
                        if st in ("relevant", "irrelevant") and pub and not period.contains(pub):
                            st = "out_of_window"
                        self.stats["cached"] += 1
                        self.stats[st] += 1
                        continue
                if self.limit and self.stats["fetched"] >= self.limit:
                    self.log.info("достигнут лимит --limit %s", self.limit)
                    break

                now = dt.datetime.now(z)
                try:
                    page = fetcher.get(url)
                except RobotsDisallowed:
                    self.stats["robots_blocked"] += 1
                    visited.add(url, "robots_blocked", ts=to_iso(now))
                    continue
                except AntiBotDetected as e:
                    self.info["status"] = "blocked_antibot"
                    self.log.error("антибот-защита на %s (%s) — источник остановлен, обход защиты не выполняется",
                                   e.url, e.reason)
                    break
                except FetchError as e:
                    self.stats["errors"] += 1
                    consecutive_err += 1
                    self.log.warning("ошибка загрузки: %s", e)
                    visited.add(url, "error", ts=to_iso(now), error=str(e), http=e.status)
                    if consecutive_err >= max_err:
                        self.info["status"] = "aborted_errors"
                        self.log.error("%d ошибок подряд — источник остановлен", consecutive_err)
                        break
                    continue
                consecutive_err = 0
                self.stats["fetched"] += 1

                try:
                    ex = extractor.extract(page.content, page.url, ref=now)
                except Exception as e:  # noqa: BLE001
                    self.stats["extract_failed"] += 1
                    self.log.warning("ошибка извлечения %s: %r", url, e)
                    visited.add(url, "extract_failed", ts=to_iso(now), error=repr(e))
                    continue
                pub = ex.published_at
                origin = ex.published_origin
                if pub is None and cand.date_hint:
                    pub = dt.datetime.combine(cand.date_hint, dt.time(), z)
                    origin = "hint"
                if pub is not None and not period.contains(pub):
                    self.stats["out_of_window"] += 1
                    visited.add(url, "out_of_window", ts=to_iso(now), published=to_iso(pub))
                    continue
                if not cand.date_hint and pub is not None:
                    self.days[pub.date().isoformat()] += 1
                if len(ex.text) < min_len:
                    self.stats["extract_failed"] += 1
                    self.log.info("слишком короткий текст (%d) %s", len(ex.text), url)
                    visited.add(url, "extract_failed", ts=to_iso(now), published=to_iso(pub),
                                error=f"text_len={len(ex.text)}")
                    continue
                rel = self.matcher.match(ex.title, ex.subtitle, ex.text, ex.lead)
                if not rel.relevant:
                    self.stats["irrelevant"] += 1
                    visited.add(url, "irrelevant", ts=to_iso(now), published=to_iso(pub))
                    continue
                # -------------------------------
                rec = {
                    "id": article_id(self.sid, url), "url": url, "source": self.sid,
                    "source_name": scfg.get("name", self.sid), "source_priority": int(scfg.get("priority", 1)),
                    "title": ex.title, "subtitle": ex.subtitle, "lead": ex.lead, "text": ex.text,
                    "text_len": len(ex.text), "published_at": to_iso(pub), "published_at_origin": origin,
                    "author": ex.author, "collected_at": to_iso(now), "is_ad": ex.is_ad,
                    "body_method": ex.body_method, "parser_version": __version__,
                }
                raw.append(rec)
                self.stats["relevant"] += 1
                visited.add(url, "relevant", ts=to_iso(now), published=to_iso(pub))
                self.log.info("+ релевантная: %s | %s", (ex.title or "")[:90], url)
        except AntiBotDetected as e:
            self.info["status"] = "blocked_antibot"
            self.log.error("антибот-защита на служебной странице %s — источник остановлен", e.url)
        finally:
            for k, v in discovery.stats.items():
                self.stats[f"discovery_{k}"] += v
            if self.info["status"] == "ok":
                if self.stats["robots_blocked"] or any(
                    v for k, v in discovery.stats.items() if k.endswith("pages_robots_blocked")
                ):
                    self.info["status"] = "incomplete_robots"
                elif self.stats["errors"] or self.stats["extract_failed"] or any(
                    v for k, v in discovery.stats.items() if k.endswith("page_errors")
                ):
                    self.info["status"] = "incomplete_errors"
                elif not self.stats["discovered"]:
                    self.info["status"] = "no_candidates"


@exclusive
def crawl(cfg: Config, sources: list[str], period: Period, limit: int | None = None,
          refresh: bool = False) -> list[dict]:
    shared = Shared(cfg)
    matcher = RelevanceMatcher(cfg.keywords)
    workers = max(1, int(cfg.http.get("parallel_sources", 3)))
    log.info("Сбор: период %s, источники: %s", period, ", ".join(sources))
    results = []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="src") as ex:
        futs = {ex.submit(SourceRunner(s, cfg, shared, period, matcher, limit, refresh).run): s for s in sources}
        for f in as_completed(futs):
            results.append(f.result())
    run_dir = cfg.path("reports_dir") / "runs"
    run_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    (run_dir / f"crawl_{stamp}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
    return results


# ====================================================================== build
@exclusive
def build_dataset(cfg: Config, period: Period, txt: bool | None = None) -> tuple[list[dict], dict]:
    matcher = RelevanceMatcher(cfg.keywords)
    labeler = WeakLabeler(cfg.taxonomy)
    raw_dir = cfg.path("raw_dir")
    database = Database(database_path(cfg))
    # Retain imported articles even when data/raw is absent (e.g. a Git clone).
    baseline = {r['url']: r for r in read_jsonl(cfg.path('jsonl'))}
    baseline.update({r['url']: r for r in database.all_records()})
    by_url: dict[str, dict] = dict(baseline)
    for p in sorted(raw_dir.glob("*.jsonl")):
        for r in read_jsonl(p):
            old = baseline.get(r['url'], {})
            for key in ('sentiment', 'topic', 'topic_primary'):
                if old.get(key) is not None:
                    r[key] = old[key]
            by_url[r["url"]] = r
    info = Counter(raw_total=len(by_url))
    records = []
    for r in by_url.values():
        tz = cfg.sources.get(r["source"], {}).get("timezone", cfg.timezone)
        pub = parse_iso(r.get("published_at") or "", tz)
        if not period.contains(pub):
            info["outside_period"] += 1
            continue
        rel = matcher.match(r.get("title"), r.get("subtitle"), r.get("text", ""), r.get("lead"))
        if not rel.relevant:
            info["no_longer_relevant"] += 1
            continue
        ctx = mention_context(r.get("text", ""), rel.text_spans)
        title, lead = r.get("title") or "", r.get("lead") or ""
        tp = labeler.topics_for(title, lead, ctx, r.get("text", ""))
        st = labeler.sentiment_for(title, lead, ctx)
        r.update({
            "matched_keywords": rel.labels,
            "matched_fragments": rel.matched,
            "relevance_score": rel.score,
            "mention_prominence": rel.prominence,
            "mention_count": rel.mentions,
            "topic_candidates": tp.candidates,
            "topic_candidates_scores": tp.scores,
            "sentiment_candidate": st.label,
            "sentiment_candidate_score": st.score,
            "sentiment_candidate_hits": {"positive": st.pos_hits, "negative": st.neg_hits},
            "sentiment": r.get("sentiment"),
            "topic": r.get("topic"),
            "topic_primary": r.get("topic_primary"),
        })
        records.append(r)
    records.sort(key=lambda r: (r.get("published_at") or "", r["source"], r["id"]))
    d = cfg.dedup
    info.update(assign_duplicates(records, int(d.get("shingle_size", 4)), float(d.get("jaccard_threshold", 0.5)),
                                  float(d.get("containment_threshold", 0.8)), float(d.get("event_threshold", 0.45)),
                                  int(d.get("event_max_days", 3))))
    final = [{k: r.get(k) for k in RECORD_KEYS} for r in reversed(records)]
    info['database_synced'] = database.upsert(final)
    n = write_jsonl_atomic(cfg.path("jsonl"), final)
    info["written"] = n
    do_txt = cfg.settings.get("output", {}).get("txt_export", True) if txt is None else txt
    if do_txt:
        info["txt_files"] = export_txt(final, cfg.path("txt_dir"))
    log.info("Датасет: %d статей → %s", n, cfg.path("jsonl"))
    return final, dict(info)


def export_txt(records: list[dict], txt_dir: Path) -> int:
    txt_dir.mkdir(parents=True, exist_ok=True)
    for old in txt_dir.rglob("*.txt"):  # каталог целиком генерируется парсером
        old.unlink()
    for r in records:
        d = txt_dir / r["source"]
        d.mkdir(parents=True, exist_ok=True)
        day = (r.get("published_at") or "0000-00-00")[:10]
        body = "\n".join([
            f"Заголовок: {r.get('title') or ''}",
            f"Источник: {r.get('source_name')} ({r.get('source')})",
            f"URL: {r.get('url')}",
            f"Дата публикации: {r.get('published_at') or ''}",
            f"Автор: {r.get('author') or ''}",
            f"Темы-кандидаты: {', '.join(r.get('topic_candidates') or [])}",
            f"Тональность-кандидат: {r.get('sentiment_candidate')}",
            f"Группа дублей: {r.get('dup_group')} (размер {r.get('dup_group_size')})",
            "",
            f"ЛИД: {r.get('lead') or ''}",
            "",
            r.get("text") or "",
            "",
        ])
        (d / f"{day}_{r['id']}.txt").write_text(body, encoding="utf-8")
    return len(records)


def load_last_runs(cfg: Config) -> dict[str, dict]:
    out = {}
    for p in cfg.path("state_dir").glob("*_last_run.json"):
        try:
            info = json.loads(p.read_text(encoding="utf-8"))
            out[info["source"]] = info
        except (json.JSONDecodeError, KeyError):
            continue
    return out
