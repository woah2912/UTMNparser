"""Дедупликация без удаления.

Два вида похожести:
  copy       — тексты почти совпадают (шинглы: Жаккар или доля вхождения короткого текста в длинный);
               точные копии дополнительно видны по одинаковому text_hash;
  same_event — одно событие, пересказанное разными словами (типично для разных СМИ):
               TF-IDF-косинус по заголовку, подзаголовку и началу текста + близость дат публикации.
Обе связи объединяются в группы dup_group (каноническая запись — самая ранняя).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
import zlib
from collections import Counter

_STOP = set("""этот этого этой также которые который которая которых более может будет было были года году
тюмени тюменской области тюменская тюменский тюменского тюменцы тюменцев тюменец сообщает рассказал
рассказали отметил отметила словам после время своей своих очень""".split())


def normalize_text(t: str) -> str:
    t = (t or "").lower().replace("ё", "е")
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def text_hash(t: str) -> str:
    return hashlib.sha1(normalize_text(t).encode("utf-8")).hexdigest()


def shingles(t: str, k: int = 4) -> set[int]:
    w = normalize_text(t).split()
    if len(w) < k:
        return {zlib.crc32(" ".join(w).encode())} if w else set()
    return {zlib.crc32(" ".join(w[i:i + k]).encode()) for i in range(len(w) - k + 1)}


def _stems(s: str | None) -> list[str]:
    s = (s or "").lower().replace("ё", "е")
    return [w[:6] for w in re.findall(r"[а-яa-z]{4,}", s) if w not in _STOP]


def event_vectors(records: list[dict], head_chars: int = 800) -> list[dict[str, float]]:
    docs = [Counter(_stems(r.get("title")) * 2 + _stems(r.get("subtitle")) + _stems((r.get("text") or "")[:head_chars]))
            for r in records]
    n = len(docs)
    df = Counter(t for d in docs for t in d)
    out = []
    for d in docs:
        v = {t: tf * math.log((n + 1) / (df[t] + 0.5)) for t, tf in d.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        out.append({t: x / norm for t, x in v.items()})
    return out


def _cos(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(t, 0.0) for t, x in a.items())


def _date(r: dict) -> dt.date | None:
    try:
        return dt.date.fromisoformat((r.get("published_at") or "")[:10])
    except ValueError:
        return None


class _DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def assign_duplicates(records: list[dict], k: int = 4, jaccard_thr: float = 0.5,
                      containment_thr: float = 0.8, event_thr: float = 0.45,
                      event_max_days: int = 3) -> dict:
    """Заполняет у записей: text_hash, dup_group, dup_group_size, is_dup_canonical, similar_articles.

    Записи должны быть отсортированы по дате публикации (ранние — первыми).
    """
    n = len(records)
    sh = [shingles(r.get("text", ""), k) for r in records]
    ev = event_vectors(records)
    dates = [_date(r) for r in records]
    dsu = _DSU(n)
    similar: list[list[dict]] = [[] for _ in range(n)]
    cnt = Counter()
    for r in records:
        r["text_hash"] = text_hash(r.get("text", ""))
    for i in range(n):
        for j in range(i + 1, n):
            kind, sim = None, 0.0
            a, b = sh[i], sh[j]
            if records[i]["text_hash"] == records[j]["text_hash"]:
                kind, sim = "copy", 1.0
                cnt["exact_pairs"] += 1
            elif a and b:
                inter = len(a & b)
                if inter:
                    jac = inter / (len(a) + len(b) - inter)
                    cont = inter / min(len(a), len(b))
                    if jac >= jaccard_thr or cont >= containment_thr:
                        kind, sim = "copy", round(max(jac, cont), 3)
                        cnt["near_copy_pairs"] += 1
            if kind is None and dates[i] and dates[j] and abs((dates[j] - dates[i]).days) <= event_max_days:
                c = _cos(ev[i], ev[j])
                if c >= event_thr:
                    kind, sim = "same_event", round(c, 3)
                    cnt["same_event_pairs"] += 1
            if kind:
                dsu.union(i, j)
                similar[i].append({"id": records[j]["id"], "source": records[j]["source"],
                                   "similarity": sim, "kind": kind})
                similar[j].append({"id": records[i]["id"], "source": records[i]["source"],
                                   "similarity": sim, "kind": kind})
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(dsu.find(i), []).append(i)
    for members in groups.values():
        canon = records[min(members)]["id"]
        for i in members:
            r = records[i]
            r["dup_group"] = canon
            r["dup_group_size"] = len(members)
            r["is_dup_canonical"] = r["id"] == canon
            r["similar_articles"] = sorted(similar[i], key=lambda x: -x["similarity"])[:5]
    multi = [m for m in groups.values() if len(m) > 1]
    return {"exact_pairs": cnt["exact_pairs"], "near_copy_pairs": cnt["near_copy_pairs"],
            "same_event_pairs": cnt["same_event_pairs"], "groups_with_dups": len(multi),
            "articles_in_dup_groups": sum(len(m) for m in multi),
            "cross_source_groups": sum(1 for m in multi if len({records[i]["source"] for i in m}) > 1)}
