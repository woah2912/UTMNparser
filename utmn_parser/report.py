"""Отчёт: источники (собрано / ошибки / отфильтровано), темы, тональность, дубли, готовность."""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path

from utmn_db.records import validate_jsonl
from utmn_nlp.topics import WeakLabeler

from .config import Config, Period
from .pipeline import build_dataset, load_last_runs

STATUS_RU = {
    "ok": "OK",
    "skipped_ai_optout": "пропущен: robots.txt запрещает AI-краулеры",
    "blocked_robots": "пропущен: robots.txt запрещает обход",
    "incomplete_robots": "неполный обход: часть страниц запрещена robots.txt",
    "incomplete_errors": "неполный обход: ошибки загрузки или извлечения",
    "invalid_config": "ошибка конфигурации источника",
    "no_candidates": "не найдено ссылок на статьи",
    "blocked_antibot": "остановлен: антибот-защита",
    "aborted_errors": "остановлен: много ошибок подряд",
    "error": "ошибка",
}
SENT_RU = {"positive": "позитивная", "neutral": "нейтральная", "negative": "негативная"}


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}%" if b else "—"


def _ranges(days: list[str]) -> str:
    """['2026-10-01','2026-10-02','2026-10-05'] → '01.10–02.10, 05.10'"""
    ds = sorted(dt.date.fromisoformat(d) for d in days)
    out, i = [], 0
    while i < len(ds):
        j = i
        while j + 1 < len(ds) and (ds[j + 1] - ds[j]).days == 1:
            j += 1
        out.append(f"{ds[i]:%d.%m}" if i == j else f"{ds[i]:%d.%m}–{ds[j]:%d.%m}")
        i = j + 1
    return ", ".join(out)


def _table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if v is None else str(v) for v in r) + " |")
    return "\n".join(out)


def build_dataset_report(cfg: Config, period: Period) -> dict:
    records, info = build_dataset(cfg, period)
    topics = WeakLabeler(cfg.taxonomy).topic_names + ["прочее"]
    validation = validate_jsonl(cfg.path("jsonl"), topics, (period.start, period.end))
    return build_report(cfg, period, records, info, load_last_runs(cfg), validation)


def build_report(cfg: Config, period: Period, records: list[dict], build_info: dict,
                 last_runs: dict[str, dict], validation: dict) -> dict:
    now = dt.datetime.now().astimezone()
    n = len(records)
    N = cfg.min_articles
    min_topic = float(cfg.report.get("min_topic_share", 0.05))
    min_sent = float(cfg.report.get("min_sentiment_share", 0.10))
    topic_names = [t["name"] for t in cfg.taxonomy.get("topics", [])]

    per_source = Counter(r["source"] for r in records)
    primary = Counter((r.get("topic_candidates") or ["—"])[0] for r in records)
    multi = Counter(t for r in records for t in (r.get("topic_candidates") or []))
    sent_by_src: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        if r.get("sentiment") in SENT_RU:
            sent_by_src[r["source"]][r["sentiment"]] += 1
    sent = sum(sent_by_src.values(), Counter())
    labeled = sent.total()
    prominence = Counter(r.get("mention_prominence") for r in records)
    by_month = Counter((r.get("published_at") or "")[:7] for r in records)
    canon = sum(1 for r in records if r.get("is_dup_canonical"))

    flags_topics = [t for t in topic_names if multi.get(t, 0) / n < min_topic] if n else topic_names
    flags_sent = [s for s in ("positive", "negative") if labeled and sent.get(s, 0) / labeled < min_sent]

    # ---------- markdown
    md = [f"# Отчёт: публикации о ТюмГУ в СМИ",
          "",
          f"Сформирован: {now:%d.%m.%Y %H:%M}  ",
          f"Период: **{period}** (даты включительно)  ",
          f"Файл данных: `{cfg.settings.get('output', {}).get('jsonl')}`",
          ""]

    ready = n >= N
    md += ["## 1. Готовность", "",
           _table(["Критерий", "Значение", "Статус"], [
               ["Собрано релевантных статей (N)", f"{n} из {N}", "✅" if ready else "❌ мало"],
               ["Уникальных новостей (без учёта дублей)", canon, ""],
               ["Отчёт по источникам", "есть (раздел 2)", "✅"],
               ["Распределение по темам", "есть (раздел 3)", "✅"],
               ["Разметка тональности", f"{labeled} из {n} (раздел 4)", ""],
               ["Валидация JSONL (схема, id, даты)",
                f"{validation.get('valid', 0)}/{validation.get('lines', 0)} строк валидны",
                "✅" if validation.get("ok") else "❌"],
           ]), ""]
    if not ready:
        md += [f"> Статей меньше N={N}. Варианты: расширить период до года "
               f"(`python -m utmn_parser run --extended` или `auto_extend: true` в settings.yaml), "
               f"подключить оставшиеся источники.", ""]

    # ---------- sources
    md += ["## 2. Источники", "",
           "Счётчики — по последнему запуску сбора для источника; «Из кэша» — URL, уже обработанные "
           "в прошлых запусках (повторно не загружались).", ""]
    rows = []
    scope = cfg.sources
    for sid in scope:
        s = cfg.sources[sid]
        run = last_runs.get(sid)
        st = (run or {}).get("stats", {})
        status = STATUS_RU.get((run or {}).get("status"), (run or {}).get("status")) if run else (
            "выключен" if not s.get("enabled") else "не запускался")
        mins = round(run["elapsed_sec"] / 60, 1) if run and run.get("elapsed_sec") is not None else None
        rows.append([
            s.get("name", sid), s.get("stage"), status, s.get("render"), s.get("difficulty"),
            st.get("candidates_in_window", 0) if run else None,
            st.get("fetched", 0) if run else None,
            st.get("cached", 0) if run else None,
            st.get("relevant", 0) if run else None,
            st.get("irrelevant", 0) if run else None,
            st.get("out_of_window", 0) if run else None,
            st.get("errors", 0) if run else None,
            st.get("extract_failed", 0) if run else None,
            st.get("robots_blocked", 0) if run else None,
            per_source.get(sid, 0),
            mins,
            (run or {}).get("sec_per_fetched_article"),
        ])
    md += [_table(["Источник", "Этап", "Статус", "Загрузка", "Сложность", "Кандидатов в периоде",
                   "Загружено", "Из кэша", "Релевантных", "Отфильтровано (нерелевантные)", "Вне периода",
                   "Ошибки загрузки", "Пустой/короткий текст (<200 симв.)", "Запрещено robots", "В датасете", "Время, мин",
                   "сек/статью"], rows), ""]
    md += ["### Способ обхода архива и примечания", ""]
    for sid in scope:
        s = cfg.sources[sid]
        note = f" — _{s['status_note']}_" if s.get("status_note") else ""
        md.append(f"- **{s.get('name', sid)}** (`{sid}`, {s.get('discovery', {}).get('method')}): "
                  f"{s.get('archive_method', '')}{note}")
        run = last_runs.get(sid)
        if run and run.get("coverage_by_day"):
            total_days = (period.end - period.start).days + 1
            covered = sum(1 for d in run["coverage_by_day"] if period.start.isoformat() <= d <= period.end.isoformat())
            gaps = [d for d in run.get("days_without_articles", [])
                    if period.start.isoformat() <= d <= period.end.isoformat()]
            md.append(f"  - Покрытие периода: статьи найдены за {covered} из {total_days} дней"
                      + (f"; дни без статей: {_ranges(gaps)}" if gaps else " — пробелов нет"))
    md.append("")

    # ---------- topics
    md += ["## 3. Распределение по темам (предварительно, по ключевым словам)", "",
           "«Основная» — первая тема-кандидат; «Любая» — статья попала в тему хотя бы одним кандидатом "
           "(multi-label, сумма > 100%).", ""]
    rows = []
    for t in topic_names:
        rows.append([t, primary.get(t, 0), _pct(primary.get(t, 0), n), multi.get(t, 0), _pct(multi.get(t, 0), n),
                     "⚠️ мало" if t in flags_topics else ""])
    md += [_table(["Тема", "Основная", "%", "Любая", "%", "Флаг"], rows), ""]

    # ---------- sentiment
    md += ["## 4. Тональность по отношению к ТюмГУ", "",
           f"Оценка заполнена у {labeled} из {n} публикаций. Доли рассчитаны среди размеченных публикаций.", ""]
    rows = [[SENT_RU[s], sent.get(s, 0), _pct(sent.get(s, 0), labeled),
             "⚠️ мало" if s in flags_sent else ""] for s in ("positive", "neutral", "negative")]
    md += [_table(["Тональность", "Статей", "%", "Флаг"], rows), ""]
    rows = []
    for sid in sorted(sent_by_src):
        c = sent_by_src[sid]
        tot = sum(c.values())
        rows.append([cfg.sources.get(sid, {}).get("name", sid), tot,
                     f"{c.get('positive', 0)} ({_pct(c.get('positive', 0), tot)})",
                     f"{c.get('neutral', 0)} ({_pct(c.get('neutral', 0), tot)})",
                     f"{c.get('negative', 0)} ({_pct(c.get('negative', 0), tot)})"])
    if rows:
        md += [_table(["Источник", "Всего", "Позитив", "Нейтрально", "Негатив"], rows), ""]
    if flags_sent:
        md += [f"> ⚠️ Мало материалов с тональностью: {', '.join(SENT_RU[s] for s in flags_sent)} "
               f"(< {min_sent:.0%}). Учесть при расширении периода/источников; для обучения — "
               f"стратифицированная выборка или взвешивание классов.", ""]

    # ---------- misc
    md += ["## 5. Дубликаты и заметность упоминаний", "",
           _table(["Показатель", "Значение"], [
               ["Групп похожих новостей (≥2 статьи)", build_info.get("groups_with_dups", 0)],
               ["Статей в таких группах", build_info.get("articles_in_dup_groups", 0)],
               ["Из них групп из разных СМИ", build_info.get("cross_source_groups", 0)],
               ["Пар точных копий (одинаковый text_hash)", build_info.get("exact_pairs", 0)],
               ["Пар почти одинаковых текстов (copy)", build_info.get("near_copy_pairs", 0)],
               ["Пар «то же событие другими словами» (same_event)", build_info.get("same_event_pairs", 0)],
               ["ТюмГУ в заголовке", prominence.get("title", 0)],
               ["ТюмГУ в лиде", prominence.get("lead", 0)],
               ["Несколько упоминаний в тексте", prominence.get("body_multi", 0)],
               ["Одно упоминание в тексте (вскользь)", prominence.get("body_single", 0)],
               ["Помечено как реклама (is_ad)", sum(1 for r in records if r.get("is_ad"))],
               ["Есть автор", f"{sum(1 for r in records if r.get('author'))} из {n}"],
           ]), ""]
    if by_month:
        md += ["### По месяцам", "", _table(["Месяц", "Статей"], sorted(by_month.items())), ""]

    report = {
        "generated_at": now.isoformat(timespec="seconds"),
        "period": {"from": period.start.isoformat(), "to": period.end.isoformat()},
        "total": n, "min_articles": N, "ready": ready, "unique_news": canon,
        "per_source": dict(per_source),
        "topics_primary": dict(primary), "topics_any": dict(multi),
        "sentiment": dict(sent), "sentiment_by_source": {k: dict(v) for k, v in sent_by_src.items()},
        "sentiment_labeled": labeled,
        "flags": {"topics_low": flags_topics, "sentiment_low": flags_sent},
        "prominence": dict(prominence), "by_month": dict(by_month),
        "dedup": {k: build_info.get(k) for k in ("groups_with_dups", "articles_in_dup_groups", "cross_source_groups",
                                                 "exact_pairs", "near_copy_pairs", "same_event_pairs")},
        "build": build_info, "validation": validation,
        "last_runs": {k: v for k, v in last_runs.items() if k in scope},
    }
    out_dir = cfg.path("reports_dir")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def write_check_report(path: Path, rows: list[list], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    md = ["# Проверка источников (robots.txt, AI-opt-out, доступность)", "",
          f"Сформирован: {dt.datetime.now():%d.%m.%Y %H:%M}", "", _table(headers, rows), ""]
    path.write_text("\n".join(md), encoding="utf-8")
