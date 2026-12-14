"""Схема записи итогового JSONL и валидация датасета."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, field_validator, model_validator


LEGACY_SENTIMENT_FIELDS = ("sentiment_candidate", "sentiment_candidate_score", "sentiment_candidate_hits")


class SimilarArticle(BaseModel):
    id: str
    source: str
    similarity: float = Field(ge=0, le=1.0001)
    kind: Literal["copy", "same_event"]


class Article(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    url: HttpUrl
    source: str
    source_name: str
    source_priority: int
    title: str = Field(min_length=3)
    subtitle: Optional[str] = None
    lead: str = Field(min_length=1)
    text: str = Field(min_length=100)
    text_len: int
    published_at: dt.datetime
    published_at_origin: Optional[str] = None
    author: Optional[str] = None
    collected_at: dt.datetime
    is_ad: bool
    matched_keywords: list[str] = Field(min_length=1)
    matched_fragments: dict[str, list[str]]
    relevance_score: float
    mention_prominence: Literal["title", "lead", "body_multi", "body_single"]
    mention_count: int
    topic_candidates: list[str] = Field(min_length=1)
    topic_candidates_scores: dict[str, float]
    # таргеты — заполняются при разметке
    sentiment: Optional[Literal["positive", "neutral", "negative"]] = None
    topic: Optional[list[str]] = None
    topic_primary: Optional[str] = None
    text_hash: str = Field(min_length=40, max_length=40)
    dup_group: str
    dup_group_size: int = Field(ge=1)
    is_dup_canonical: bool
    similar_articles: list[SimilarArticle]
    parser_version: str

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_exports(cls, data):
        if isinstance(data, dict):
            return {key: value for key, value in data.items() if key not in LEGACY_SENTIMENT_FIELDS}
        return data

    @field_validator("published_at", "collected_at")
    @classmethod
    def _aware(cls, v: dt.datetime) -> dt.datetime:
        if v.tzinfo is None:
            raise ValueError("дата должна содержать часовой пояс")
        return v


def validate_jsonl(path: Path, topic_names: list[str] | None = None,
                   period: tuple[dt.date, dt.date] | None = None) -> dict:
    res = {"path": str(path), "lines": 0, "valid": 0, "errors": [], "duplicate_ids": 0,
           "out_of_period": 0, "unknown_topics": 0}
    ids = set()
    if not path.exists():
        res["errors"].append("файл не найден")
        return res
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            res["lines"] += 1
            try:
                a = Article.model_validate(json.loads(line))
            except (json.JSONDecodeError, ValidationError) as e:
                if len(res["errors"]) < 20:
                    res["errors"].append(f"строка {n}: {str(e)[:300]}")
                continue
            res["valid"] += 1
            if a.id in ids:
                res["duplicate_ids"] += 1
            ids.add(a.id)
            if period and not (period[0] <= a.published_at.date() <= period[1]):
                res["out_of_period"] += 1
            if topic_names and any(t not in topic_names for t in a.topic_candidates):
                res["unknown_topics"] += 1
    res["ok"] = (res["lines"] > 0 and res["valid"] == res["lines"] and res["duplicate_ids"] == 0
                 and res["out_of_period"] == 0 and res["unknown_topics"] == 0)
    return res
