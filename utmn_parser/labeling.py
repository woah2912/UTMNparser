"""Предварительная (weak) разметка: темы-кандидаты и тональность по словарям из taxonomy.yaml.

Это подсказки для разметчика, а не таргеты: поля sentiment / topic / topic_primary остаются пустыми.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+(?=[«\"(„А-ЯЁA-Z0-9])")
_L = "а-яёa-z"


def compile_terms(terms: list[str]) -> list[tuple[str, re.Pattern]]:
    """Основа слова → regex с начала слова; "re:..." → как есть; несколько слов → окончания у каждого."""
    out = []
    for t in terms or []:
        t = str(t)
        if t.startswith("re:"):
            rx = t[3:]
        else:
            words = t.split()
            rx = r"\s+".join(re.escape(w) + rf"[{_L}]*" for w in words)
            rx = rf"(?<![{_L}])" + rx
        out.append((t, re.compile(rx, re.I)))
    return out


def split_sentences(text: str) -> list[str]:
    sents = []
    for para in (text or "").split("\n"):
        para = para.strip()
        if para:
            sents.extend(s.strip() for s in _SENT_SPLIT.split(para) if s.strip())
    return sents


def mention_context(text: str, spans: list[tuple[int, int]], window: int = 1) -> str:
    """Предложения, где упомянут ТюмГУ, ± window соседних."""
    if not spans or not text:
        return ""
    # границы предложений в исходном тексте
    bounds, pos = [], 0
    for s in split_sentences(text):
        i = text.find(s, pos)
        if i < 0:
            continue
        bounds.append((i, i + len(s), s))
        pos = i + len(s)
    idx = set()
    for a, _b in spans:
        for k, (s0, s1, _s) in enumerate(bounds):
            if s0 <= a < s1:
                idx.update(range(max(0, k - window), min(len(bounds), k + window + 1)))
                break
    return " ".join(bounds[k][2] for k in sorted(idx))


def _count(rx: re.Pattern, s: str, cap: int = 3) -> int:
    if not s:
        return 0
    return min(sum(1 for _ in rx.finditer(s)), cap)


@dataclass
class TopicResult:
    candidates: list[str]
    scores: dict[str, float]
    hits: dict[str, list[str]]


@dataclass
class SentimentResult:
    label: str
    score: float
    pos_hits: list[str]
    neg_hits: list[str]


class WeakLabeler:
    def __init__(self, taxonomy: dict):
        self.tax = taxonomy
        self.max_labels = int(taxonomy.get("max_labels", 3))
        self.min_score = float(taxonomy.get("min_score", 2.0))
        self.rel = float(taxonomy.get("relative_score", 0.35))
        self.topics = []
        self.names = {}
        for t in taxonomy.get("topics", []):
            self.names[t["id"]] = t["name"]
            self.topics.append((t["id"], t["name"], compile_terms(t.get("keywords", []))))
        fb = taxonomy.get("fallback_topic", "other")
        self.fallback = self.names.get(fb, "прочее")
        s = taxonomy.get("sentiment", {})
        self.s_w = {"title": 2.0, "lead": 1.5, "context": 1.0, **(s.get("weights") or {})}
        self.s_min = float(s.get("min_evidence", 1.5))
        self.s_thr = float(s.get("threshold", 0.34))
        self.pos = compile_terms(s.get("positive", []))
        self.neg = compile_terms(s.get("negative", []))

    @property
    def topic_names(self) -> list[str]:
        return [n for _i, n, _k in self.topics]

    def topics_for(self, title: str, lead: str, context: str, text: str) -> TopicResult:
        regions = [(title, 3.0), (lead, 2.0), (context, 1.5), (text, 0.5)]
        scores, hits = {}, {}
        for _tid, name, terms in self.topics:
            if not terms:
                continue
            sc, h = 0.0, []
            for term, rx in terms:
                part = sum(w * _count(rx, s) for s, w in regions)
                if part:
                    sc += part
                    h.append(term.removeprefix("re:"))
            if sc:
                scores[name] = round(sc, 2)
                hits[name] = h[:8]
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        top = ranked[0][1] if ranked else 0
        cands = [n for n, s in ranked if s >= self.min_score and s >= self.rel * top][: self.max_labels]
        return TopicResult(cands or [self.fallback], scores, hits)

    def sentiment_for(self, title: str, lead: str, context: str) -> SentimentResult:
        regions = [(title, self.s_w["title"]), (lead, self.s_w["lead"]), (context, self.s_w["context"])]

        def total(terms):
            sc, h = 0.0, []
            for term, rx in terms:
                part = sum(w * _count(rx, s, cap=2) for s, w in regions)
                if part:
                    sc += part
                    h.append(term.removeprefix("re:"))
            return sc, h

        p, ph = total(self.pos)
        n, nh = total(self.neg)
        tot = p + n
        if tot < self.s_min:
            return SentimentResult("neutral", 0.0, ph, nh)
        score = (p - n) / tot
        label = "positive" if score >= self.s_thr else "negative" if score <= -self.s_thr else "neutral"
        return SentimentResult(label, round(score, 3), ph, nh)
