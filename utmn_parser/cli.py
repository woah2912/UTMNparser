"""Командная строка.

  python -m utmn_parser check                     проверка robots.txt / AI-opt-out / доступности всех источников
  python -m utmn_parser crawl --stage pilot       сбор (pilot | regional | federal | all) или --sources a,b
  python -m utmn_parser build                     разметка-подсказки, дедуп, JSONL + txt, отчёт
  python -m utmn_parser run --stage pilot         crawl + build (+ авторасширение периода, если включено)
  python -m utmn_parser validate                  проверка итогового JSONL
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys

from .config import Config, Period


def setup_logging(cfg: Config, verbose: bool = False) -> None:
    logs = cfg.path("logs_dir")
    logs.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    ch.setFormatter(fmt)
    fh = logging.handlers.RotatingFileHandler(logs / "crawler.log", maxBytes=5_000_000, backupCount=3,
                                              encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(fmt)
    eh = logging.handlers.RotatingFileHandler(logs / "errors.log", maxBytes=2_000_000, backupCount=3,
                                              encoding="utf-8")
    eh.setLevel(logging.WARNING)
    eh.setFormatter(fmt)
    for h in (ch, fh, eh):
        root.addHandler(h)
    for noisy in ("urllib3", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class prevent_sleep:
    """Пока идёт сбор, просит Windows не уходить в спящий режим (SetThreadExecutionState).
    Действует только на время работы процесса, системные настройки не меняет. На других ОС — ничего не делает."""

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

    def __enter__(self):
        self.ok = False
        if sys.platform == "win32":
            try:
                import ctypes
                self.ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(
                    self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED))
                if self.ok:
                    logging.getLogger("utmn").info("спящий режим Windows отложен на время сбора")
            except Exception:  # noqa: BLE001
                pass
        return self

    def __exit__(self, *exc):
        if self.ok:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)
        return False


def _period(cfg: Config, a) -> Period:
    return cfg.period(extended=getattr(a, "extended", False), date_from=getattr(a, "date_from", None),
                      date_to=getattr(a, "date_to", None))


def _sources(cfg: Config, a) -> list[str]:
    names = [s.strip() for s in a.sources.split(",")] if getattr(a, "sources", None) else None
    stage = getattr(a, "stage", None)
    return cfg.select_sources(names, None if stage == "all" else stage)


def cmd_check(cfg: Config, a) -> int:
    from .http import Fetcher, FetchError, AntiBotDetected
    from .pipeline import Shared
    from .report import write_check_report

    shared = Shared(cfg)
    agents = cfg.robots.get("ai_optout_agents", [])
    rows = []
    for sid, s in cfg.sources.items():
        base = s["base_url"]
        e = shared.robots.entry(base)
        allowed = shared.robots.allowed(base)
        optout = shared.robots.ai_optout(base, agents)
        cd = shared.robots.crawl_delay(base)
        home = "—"
        if allowed and not optout:
            f = Fetcher(cfg.http, shared.limiter, shared.robots, cfg.antibot)
            try:
                p = f.get(base)
                home = f"HTTP {p.status}, {len(p.content) // 1024} КБ, {p.elapsed:.1f} c"
            except AntiBotDetected as ex:
                home = f"антибот: {ex.reason}"
            except FetchError as ex:
                home = f"ошибка: {ex.reason} {ex.status or ''}".strip()
            finally:
                f.close()
        elif optout:
            home = "не проверялось (AI-opt-out)"
        rows.append([s.get("name", sid), sid, s.get("stage"), "да" if s.get("enabled") else "нет",
                     f"{e.mode} ({e.status})" + (f", {e.note}" if e.note else ""),
                     "да" if allowed else "НЕТ", cd or "", ", ".join(optout) or "—", home])
        print(f"{sid:14} robots={e.mode:12} allowed={allowed!s:5} crawl_delay={cd or '-':<4} "
              f"ai_optout={','.join(optout) or '-':40} home={home}")
    headers = ["Источник", "id", "Этап", "Включён", "robots.txt", "Обход разрешён", "Crawl-delay",
               "Запрет AI-краулеров", "Главная страница"]
    out = cfg.path("reports_dir") / "sources_check.md"
    write_check_report(out, rows, headers)
    print(f"\nОтчёт: {out}")
    return 0


def cmd_crawl(cfg: Config, a) -> list[dict]:
    from .pipeline import crawl
    period = _period(cfg, a)
    sources = _sources(cfg, a)
    if not sources:
        print("Нет источников для обхода (проверьте --stage/--sources и enabled в sources.yaml)")
        return []
    with prevent_sleep():
        res = crawl(cfg, sources, period, limit=a.limit, refresh=a.refresh)
    print("\nИтоги сбора:")
    for r in sorted(res, key=lambda x: x["source"]):
        st = r.get("stats", {})
        print(f"  {r['source']:14} {r['status']:18} загружено={st.get('fetched', 0):5} "
              f"релевантных={st.get('relevant', 0):4} нерелевантных={st.get('irrelevant', 0):5} "
              f"ошибок={st.get('errors', 0):3} время={r.get('elapsed_sec', 0) / 60:.1f} мин "
              f"({r.get('sec_per_fetched_article') or '-'} с/статью)")
    return res


def cmd_build(cfg: Config, a, sources_scope: list[str] | None = None) -> dict:
    from .labeling import WeakLabeler
    from .pipeline import build_dataset, load_last_runs
    from .report import build_report
    from .schema import validate_jsonl

    period = _period(cfg, a)
    records, info = build_dataset(cfg, period, txt=False if getattr(a, "no_txt", False) else None)
    v = validate_jsonl(cfg.path("jsonl"), WeakLabeler(cfg.taxonomy).topic_names + ["прочее"],
                       (period.start, period.end))
    rep = build_report(cfg, period, records, info, load_last_runs(cfg), v, sources_scope)
    print(f"\nДатасет: {len(records)} статей → {cfg.path('jsonl')}")
    print(f"Валидация: {'OK' if v.get('ok') else 'ЕСТЬ ОШИБКИ'} ({v['valid']}/{v['lines']})")
    for err in v.get("errors", [])[:5]:
        print("   ", err)
    print(f"Отчёт: {cfg.path('reports_dir') / 'report.md'}")
    return rep


def cmd_run(cfg: Config, a) -> int:
    cmd_crawl(cfg, a)
    rep = cmd_build(cfg, a)
    if not rep["ready"] and cfg.auto_extend and not a.extended:
        print(f"\nСобрано {rep['total']} < N={cfg.min_articles} — расширяю период (auto_extend)")
        a.extended = True
        a.date_from = a.date_to = None
        cmd_crawl(cfg, a)
        rep = cmd_build(cfg, a)
    return 0


def cmd_extract(cfg: Config, a) -> int:
    """Отладка селекторов: показать, что извлекается из конкретных URL."""
    import datetime as dt
    from .dates import zone
    from .extract import Extractor
    from .pipeline import Shared, make_fetcher
    from .relevance import RelevanceMatcher

    scfg = cfg.sources[a.source]
    shared = Shared(cfg)
    f = make_fetcher(cfg, shared, scfg, a.js or (scfg.get("render") == "js" and not a.static))
    x = Extractor(scfg, cfg.extract)
    m = RelevanceMatcher(cfg.keywords)
    try:
        for url in a.urls:
            page = f.get(url)
            ex = x.extract(page.content, page.url, dt.datetime.now(zone(scfg.get("timezone", cfg.timezone))))
            rel = m.match(ex.title, ex.subtitle, ex.text, ex.lead)
            print("=" * 100)
            print("URL:      ", url, f"(HTTP {page.status}, {page.elapsed:.2f} c)")
            print("title:    ", ex.title)
            print("published:", ex.published_at, f"[{ex.published_origin}]")
            print("author:   ", ex.author)
            print("subtitle: ", ex.subtitle)
            print("lead:     ", ex.lead)
            print(f"text:      {len(ex.text)} симв., {len(ex.paragraphs)} абзацев, метод={ex.body_method}, реклама={ex.is_ad}")
            for p in ex.paragraphs[:4]:
                print("   |", p[:160])
            if len(ex.paragraphs) > 4:
                print("   | ...")
                print("   |", ex.paragraphs[-1][:160])
            print("relevant: ", rel.relevant, rel.score, rel.matched, rel.prominence)
    finally:
        f.close()
    return 0


def cmd_validate(cfg: Config, a) -> int:
    from .labeling import WeakLabeler
    from .schema import validate_jsonl
    period = _period(cfg, a)
    v = validate_jsonl(cfg.path("jsonl"), WeakLabeler(cfg.taxonomy).topic_names + ["прочее"],
                       (period.start, period.end))
    print({k: v[k] for k in ("lines", "valid", "duplicate_ids", "out_of_period", "unknown_topics", "ok")})
    for err in v["errors"][:10]:
        print("  ", err)
    return 0 if v["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="utmn_parser", description="Сбор публикаций о ТюмГУ из СМИ")
    p.add_argument("--config", default=None, help="каталог с YAML-конфигами (по умолчанию ./config)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def period_args(sp):
        sp.add_argument("--from", dest="date_from", help="начало периода ГГГГ-ММ-ДД (перекрывает конфиг)")
        sp.add_argument("--to", dest="date_to", help="конец периода ГГГГ-ММ-ДД")
        sp.add_argument("--extended", action="store_true", help="расширенный период из settings.yaml (до года)")

    def source_args(sp):
        sp.add_argument("--stage", choices=["pilot", "regional", "federal", "all"], default=None,
                        help="этап: pilot — пилотные; regional — все включённые региональные; all — все включённые")
        sp.add_argument("--sources", help="список id через запятую (перекрывает --stage и enabled)")
        sp.add_argument("--limit", type=int, default=None, help="макс. загружаемых статей на источник (для тестов)")
        sp.add_argument("--refresh", action="store_true", help="игнорировать журнал посещённых URL")

    sub.add_parser("check", help="проверить robots.txt / AI-opt-out / доступность всех источников")
    sub.add_parser('db-migrate', help='обновить схему и справочники SQLite')
    sub.add_parser('db-import', help='импортировать итоговый JSONL в SQLite без загрузки сайтов')
    sp = sub.add_parser('analyze-sentiment', help='проверить тональность публикаций через локальную Qwen')
    sp.add_argument('--port', type=int, default=8081, help='порт локального сервера llama.cpp')
    sp.add_argument('--limit', type=int, default=20, help='максимум публикаций за запуск')
    sp.add_argument('--article-id', action='append', default=[], help='анализ конкретной статьи, можно повторить')
    sub.add_parser('update', help='дозагрузка до сегодня, SQLite, JSONL и отчёт')
    sub.add_parser('worker', help='отдельный процесс автосбора без веб-сервера')
    sp = sub.add_parser('serve', help='дашборд и автоматический сбор каждые 30 минут')
    sp.add_argument('--host', default='127.0.0.1')
    sp.add_argument('--port', type=int, default=8000)
    sp.add_argument('--no-scheduler', action='store_true', help='только дашборд, без загрузки сайтов')
    sp = sub.add_parser("crawl", help="собрать статьи")
    period_args(sp)
    source_args(sp)
    sp = sub.add_parser("build", help="собрать датасет и отчёт из собранного")
    period_args(sp)
    sp.add_argument("--no-txt", action="store_true", help="не делать txt-выгрузку")
    sp = sub.add_parser("run", help="crawl + build")
    period_args(sp)
    source_args(sp)
    sp.add_argument("--no-txt", action="store_true")
    sp = sub.add_parser("validate", help="проверить итоговый JSONL")
    period_args(sp)
    sp = sub.add_parser("extract", help="отладка: извлечь поля из URL статей источника")
    sp.add_argument("--source", required=True)
    sp.add_argument("--static", action="store_true", help="не использовать Playwright даже для render: js")
    sp.add_argument("--js", action="store_true", help="загрузить через Playwright (проверка JS-рендеринга)")
    sp.add_argument("urls", nargs="+")

    a = p.parse_args(argv)
    cfg = Config(a.config) if a.config else Config()
    setup_logging(cfg, a.verbose)
    if a.cmd == 'worker':
        from .monitor import run_worker
        run_worker(cfg)
        return 0
    if a.cmd in ('db-migrate', 'db-import'):
        from .database import Database, database_path
        from .locking import parser_lock
        with parser_lock(cfg):
            db = Database(database_path(cfg), cfg)
            if a.cmd == 'db-migrate':
                print(f'Схема SQLite обновлена: {db.path}')
                return 0
            count = db.import_jsonl(cfg.path('jsonl'))
        print(f'В SQLite синхронизировано {count} статей: {db.path}')
        return 0
    if a.cmd == 'update':
        from .monitor import update
        with prevent_sleep():
            result = update(cfg)
        return 0 if result == 'ok' else 1
    if a.cmd == 'analyze-sentiment':
        from .database import Database, database_path
        from .sentiment import analyze_batch
        if a.limit < 1 or not 1 <= a.port <= 65535:
            p.error('укажи положительный --limit и --port в пределах 1–65535')
        path = database_path(cfg)
        if not path.is_file():
            print(f'База публикаций не найдена: {path}')
            return 1
        return analyze_batch(Database(path, cfg), a.port, a.article_id, a.limit)
    if a.cmd == 'serve':
        from .web import serve
        serve(cfg, a.host, a.port, not a.no_scheduler)
        return 0
    if a.cmd == "check":
        return cmd_check(cfg, a)
    if a.cmd == "crawl":
        cmd_crawl(cfg, a)
        return 0
    if a.cmd == "build":
        cmd_build(cfg, a)
        return 0
    if a.cmd == "run":
        return cmd_run(cfg, a)
    if a.cmd == "validate":
        return cmd_validate(cfg, a)
    if a.cmd == "extract":
        return cmd_extract(cfg, a)
    return 1
