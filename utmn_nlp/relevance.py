"""Отбор по правилам ТюмГУ из YAML и названиям объектов из SQLite."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field


@dataclass
class Relevance:
    relevant: bool
    score: float
    matched: dict[str, list[str]] = field(default_factory=dict)  # label -> найденные фрагменты
    mentions: int = 0
    in_title: bool = False
    in_subtitle: bool = False
    in_lead: bool = False
    text_spans: list[tuple[int, int]] = field(default_factory=list)  # позиции в text

    @property
    def labels(self) -> list[str]:
        return list(self.matched)

    @property
    def prominence(self) -> str:
        """Наиболее заметное место упоминания."""
        if self.in_title:
            return "title"
        if self.in_subtitle:
            return "subtitle"
        if self.in_lead:
            return "lead"
        return "body_multi" if len(self.text_spans) >= 2 else "body_single"


class RelevanceMatcher:
    def __init__(self, cfg: dict, objects: dict[str, list[str]] | None = None):
        self.threshold = float(cfg.get("threshold", 3))
        self.groups = []
        for g in cfg.get("groups", []):
            flags = 0 if g.get("case_sensitive") else re.I
            pats = [re.compile(p, flags) for p in g.get("patterns", [])]
            ctx = re.compile(g["require_context"], re.I) if g.get("require_context") else None
            self.groups.append((g["id"], g.get("label", g["id"]), float(g.get("weight", 3)), pats, ctx))
        self.exclude = [re.compile(p, re.I) for p in cfg.get("exclude_patterns", [])]
        self.objects = []
        self.object_version = None
        if objects:
            snapshot = json.dumps(objects, sort_keys=True, ensure_ascii=False)
            self.object_version = hashlib.sha256(snapshot.encode()).hexdigest()[:20]
            for names in objects.values():
                # Names from the form are literal phrases, never regular expressions.
                patterns = [re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, name.split())) + r"(?!\w)", re.I)
                            for name in names if name.strip()]
                if patterns:
                    self.objects.append((names[0], patterns))

    def _mask(self, s: str) -> str:
        for rx in self.exclude:
            s = rx.sub(lambda m: " " * len(m.group(0)), s)
        return s

    def match(self, title: str | None, subtitle: str | None, text: str, lead: str | None = None) -> Relevance:
        title, subtitle, text = title or "", subtitle or "", text or ""
        # контекст (require_context) проверяем по всей статье
        whole = f"{title}\n{subtitle}\n{lead or ''}\n{text}"
        whole_masked = self._mask(whole)
        active = [(gid, label, w, pats, ctx) for gid, label, w, pats, ctx in self.groups
                  if not ctx or ctx.search(whole_masked)]
        matched: dict[str, list[str]] = {}
        weights: dict[str, float] = {}
        counts: dict[str, int] = {}

        def scan(s: str, *, check_only=False) -> list[tuple[int, int]]:
            spans = []
            ms = self._mask(s)
            # University exclusions must not hide an explicitly selected organisation.
            groups = [(label, w, pats, ms) for _, label, w, pats, _ in active]
            groups.extend((label, self.threshold, pats, s) for label, pats in self.objects)
            for label, w, pats, haystack in groups:
                for p in pats:
                    for m in p.finditer(haystack):
                        if check_only:
                            return [m.span()]
                        frag = s[m.start():m.end()]
                        matched.setdefault(label, [])
                        if frag not in matched[label]:
                            matched[label].append(frag)
                        weights[label] = max(weights.get(label, w), w)
                        counts[label] = counts.get(label, 0) + 1
                        spans.append((m.start(), m.end()))
            return spans

        in_title = bool(scan(title))
        in_subtitle = bool(scan(subtitle))
        text_spans = sorted(set(scan(text)))
        in_lead = bool(lead) and bool(scan(lead, check_only=lead in text or lead in (title, subtitle)))
        score = sum(weights[lb] + 0.5 * min(counts[lb] - 1, 4) for lb in matched)
        return Relevance(relevant=score >= self.threshold, score=round(score, 2), matched=matched,
                         mentions=sum(counts.values()), in_title=in_title, in_subtitle=in_subtitle, in_lead=in_lead,
                         text_spans=text_spans)
