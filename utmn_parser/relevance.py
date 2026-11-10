"""Проверка релевантности статьи (упоминание ТюмГУ) по спискам из keywords.yaml."""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Relevance:
    relevant: bool
    score: float
    matched: dict[str, list[str]] = field(default_factory=dict)  # label -> найденные фрагменты
    mentions: int = 0
    in_title: bool = False
    in_lead: bool = False
    text_spans: list[tuple[int, int]] = field(default_factory=list)  # позиции в text

    @property
    def labels(self) -> list[str]:
        return list(self.matched)

    @property
    def prominence(self) -> str:
        """Насколько заметно упоминание: title | lead | body_multi | body_single."""
        if self.in_title:
            return "title"
        if self.in_lead:
            return "lead"
        return "body_multi" if len(self.text_spans) >= 2 else "body_single"


class RelevanceMatcher:
    def __init__(self, cfg: dict):
        self.threshold = float(cfg.get("threshold", 3))
        self.groups = []
        for g in cfg.get("groups", []):
            flags = 0 if g.get("case_sensitive") else re.I
            pats = [re.compile(p, flags) for p in g.get("patterns", [])]
            ctx = re.compile(g["require_context"], re.I) if g.get("require_context") else None
            self.groups.append((g["id"], g.get("label", g["id"]), float(g.get("weight", 3)), pats, ctx))
        self.exclude = [re.compile(p, re.I) for p in cfg.get("exclude_patterns", [])]

    def _mask(self, s: str) -> str:
        for rx in self.exclude:
            s = rx.sub(lambda m: " " * len(m.group(0)), s)
        return s

    def match(self, title: str | None, subtitle: str | None, text: str, lead: str | None = None) -> Relevance:
        title, subtitle, text = title or "", subtitle or "", text or ""
        # контекст (require_context) проверяем по всей статье
        whole = f"{title}\n{subtitle}\n{text}"
        whole_masked = self._mask(whole)
        active = [(gid, label, w, pats, ctx) for gid, label, w, pats, ctx in self.groups
                  if not ctx or ctx.search(whole_masked)]
        matched: dict[str, list[str]] = {}
        weights: dict[str, float] = {}
        counts: dict[str, int] = {}

        def scan(s: str) -> list[tuple[int, int]]:
            spans = []
            ms = self._mask(s)
            for _gid, label, w, pats, _ctx in active:
                for p in pats:
                    for m in p.finditer(ms):
                        frag = s[m.start():m.end()]
                        matched.setdefault(label, [])
                        if frag not in matched[label]:
                            matched[label].append(frag)
                        weights[label] = w
                        counts[label] = counts.get(label, 0) + 1
                        spans.append((m.start(), m.end()))
            return spans

        in_title = bool(scan(title))
        scan(subtitle)
        text_spans = sorted(set(scan(text)))
        in_lead = bool(lead) and any(
            p.search(self._mask(lead)) for _g, _l, _w, pats, _c in active for p in pats)
        score = sum(weights[lb] + 0.5 * min(counts[lb] - 1, 4) for lb in matched)
        return Relevance(relevant=score >= self.threshold, score=round(score, 2), matched=matched,
                         mentions=sum(counts.values()), in_title=in_title, in_lead=in_lead,
                         text_spans=text_spans)
