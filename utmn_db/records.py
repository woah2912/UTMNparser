"""Схема записи публикации и валидация корпуса."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, field_validator, model_validator


LEGACY_SENTIMENT_FIELDS = ("sentiment_candidate", "sentiment_candidate_score", "sentiment_candidate_hits")
RETIRED_ARTICLE_FIELDS = ("author", "topic", "topic_primary", "updated_at", "published_ts")
RETIRED_ARTICLE_METADATA = ("source_priority", "published_at_origin", "parser_version", "is_ad")
DERIVED_ARTICLE_FIELDS = (
    "text_len", "matched_keywords", "matched_fragments", "relevance_score", "mention_prominence",
    "mention_count", "dup_group_size", "is_dup_canonical", "similar_articles",
)


class Article(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    url: HttpUrl
    source: str
    source_name: Optional[str] = None
    title: str = Field(min_length=3)
    subtitle: Optional[str] = None
    lead: str = Field(min_length=1)
    text: str = Field(min_length=100)
    published_at: dt.datetime
    collected_at: dt.datetime
    topic_candidates: list[str] = Field(min_length=1)
    topic_candidates_scores: dict[str, float]
    sentiment: Optional[Literal["positive", "neutral", "negative"]] = None
    text_hash: str = Field(min_length=40, max_length=40)
    dup_group: str

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_exports(cls, data):
        if isinstance(data, dict):
            calculated = (*LEGACY_SENTIMENT_FIELDS, *RETIRED_ARTICLE_FIELDS,
                          *RETIRED_ARTICLE_METADATA, *DERIVED_ARTICLE_FIELDS)
            return {key: value for key, value in data.items() if key not in calculated}
        return data

    @field_validator("published_at", "collected_at")
    @classmethod
    def _aware(cls, v: dt.datetime) -> dt.datetime:
        if v.tzinfo is None:
            raise ValueError("дата должна содержать часовой пояс")
        return v


def validate_records(records: Iterable[dict], topic_names: list[str] | None = None,
                     period: tuple[dt.date, dt.date] | None = None) -> dict:
    res = {"records": 0, "valid": 0, "errors": [], "duplicate_ids": 0,
           "out_of_period": 0, "unknown_topics": 0}
    ids = set()
    for n, record in enumerate(records, 1):
        res["records"] += 1
        try:
            a = Article.model_validate(record)
        except ValidationError as e:
            if len(res["errors"]) < 20:
                res["errors"].append(f"запись {record.get('id', n)}: {str(e)[:300]}")
            continue
        res["valid"] += 1
        if a.id in ids:
            res["duplicate_ids"] += 1
        ids.add(a.id)
        if period and not (period[0] <= a.published_at.date() <= period[1]):
            res["out_of_period"] += 1
        if topic_names and any(t not in topic_names for t in a.topic_candidates):
            res["unknown_topics"] += 1
    res["ok"] = (res["records"] > 0 and res["valid"] == res["records"] and res["duplicate_ids"] == 0
                 and res["out_of_period"] == 0 and res["unknown_topics"] == 0)
    return res
