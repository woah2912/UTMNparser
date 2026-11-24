"""Проверка структуры и взаимосвязей пользовательских настроек."""
from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

Name = Annotated[str, Field(min_length=1)]
Count = Annotated[int, Field(ge=1)]
Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Ratio = Annotated[float, Field(ge=0, le=1)]
Date = Annotated[dt.date, BeforeValidator(lambda v: dt.date.fromisoformat(v) if isinstance(v, str) else v)]


class Section(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


def check_zone(name: str) -> None:
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as e:
        raise ValueError(f"неизвестный часовой пояс {name!r}") from e


class PeriodSettings(Section):
    date_from: Date
    date_to: Date
    extended_date_from: Date | None = None
    extended_date_to: Date | None = None
    min_articles: int = Field(default=0, ge=0)
    auto_extend: bool = False
    timezone: Name = "Asia/Yekaterinburg"

    @model_validator(mode="after")
    def check_dates(self):
        if self.date_from > self.date_to or (
            (self.extended_date_from or self.date_from) > (self.extended_date_to or self.date_to)
        ):
            raise ValueError("начало периода позже окончания")
        check_zone(self.timezone)
        return self


class Output(Section):
    jsonl: Name
    raw_dir: Name
    state_dir: Name
    reports_dir: Name
    logs_dir: Name
    txt_dir: Name
    txt_export: bool = True


class Http(Section):
    user_agent: Name = "UTMNMediaBot"
    robots_agent: Name = "UTMNMediaBot"
    timeout: float = Field(default=30, gt=0, allow_inf_nan=False)
    default_delay: Nonnegative = 1.5
    jitter: Nonnegative = 0.5
    max_retries: int = Field(default=3, ge=0)
    backoff_base: Nonnegative = 2
    max_consecutive_errors: Count = 15
    parallel_sources: Count = 6


class Browser(Section):
    headless: bool = True
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "domcontentloaded"
    timeout_ms: Count = 30000
    block_resources: list[Name] = Field(default_factory=list)


class Robots(Section):
    ai_optout_policy: Literal["skip", "warn"] = "skip"
    ai_optout_agents: list[Name] = Field(default_factory=list)


class Antibot(Section):
    signatures: list[Name] = Field(default_factory=list)
    redirect_markers: list[Name] = Field(default_factory=list)


def check_regexes(patterns: list[str]) -> None:
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as e:
            raise ValueError(f"неверное регулярное выражение {pattern!r}: {e}") from e


class ExtractSettings(Section):
    min_text_len: int = Field(default=200, ge=100)
    boilerplate: list[Name] = Field(default_factory=list)
    tail_boilerplate: list[Name] = Field(default_factory=list)
    ad_markers: list[Name] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_patterns(self):
        check_regexes(self.boilerplate + self.tail_boilerplate + self.ad_markers)
        return self


class Dedup(Section):
    shingle_size: Count = 4
    jaccard_threshold: Ratio = 0.5
    containment_threshold: Ratio = 0.8
    event_threshold: Ratio = 0.45
    event_max_days: int = Field(default=3, ge=0)


class Report(Section):
    min_topic_share: Ratio = 0.05
    min_sentiment_share: Ratio = 0.10


class DatabaseSettings(Section):
    path: Name = "data/monitoring.sqlite3"


class Monitor(Section):
    interval_minutes: float = Field(default=30, ge=1, allow_inf_nan=False)
    overlap_days: Count = 1


class Settings(Section):
    period: PeriodSettings
    output: Output
    http: Http = Field(default_factory=Http)
    robots: Robots = Field(default_factory=Robots)
    antibot: Antibot = Field(default_factory=Antibot)
    playwright: Browser = Field(default_factory=Browser)
    extract: ExtractSettings = Field(default_factory=ExtractSettings)
    dedup: Dedup = Field(default_factory=Dedup)
    report: Report = Field(default_factory=Report)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    monitor: Monitor = Field(default_factory=Monitor)


class DiscoverySettings(BaseModel):
    # У специализированных адаптеров есть дополнительные настройки поиска.
    model_config = ConfigDict(strict=True, extra="allow")
    method: Literal["listing", "date_archive", "sitemap", "pages", "rss", "multi", "scroll", "rg_api"]
    pages: list[Name] = Field(default_factory=list)
    feeds: list[Name] = Field(default_factory=list)
    sitemaps: list[Name] = Field(default_factory=list)
    parts: list[DiscoverySettings] = Field(default_factory=list)
    roots: list[dict[str, Name]] = Field(default_factory=list)
    url_template: Name | None = None
    first_page_url: Name | None = None
    max_pages: Count = 200
    start_page: int = Field(default=1, ge=0)
    max_pages_per_day: Count = 5
    stop_after_old_pages: Count = 2
    article_url_regex: Name | None = None
    exclude_url_regex: Name | None = None
    url_date_regex: Name | None = None

    @model_validator(mode="after")
    def check_patterns(self):
        check_regexes([v for k, v in self.model_dump().items()
                       if k.endswith("_regex") and v is not None])
        return self

    def validate_entries(self, render: str) -> None:
        if self.method == "listing":
            templates = [root.get("url_template") or self.url_template for root in self.roots]
            if not templates:
                templates = [self.url_template]
            if any(not template or "{page}" not in template for template in templates):
                raise ValueError("listing требует url_template с {page} в каждой ленте")
        required = {"pages": "pages", "rss": "feeds", "sitemap": "sitemaps",
                    "multi": "parts", "date_archive": "url_template"}
        field = required.get(self.method)
        if field and not getattr(self, field):
            raise ValueError(f"discovery.{field} не может быть пустым для метода {self.method}")
        if self.method == "scroll" and render != "js":
            raise ValueError("scroll требует render: js")
        if self.method == "scroll" and not self.first_page_url:
            raise ValueError("scroll требует discovery.first_page_url")
        for part in self.parts:
            part.validate_entries(render)


class SourceExtract(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    body_strategy: list[Literal["selector", "jsonld", "trafilatura", "heuristic"]] = Field(
        default_factory=lambda: ["selector", "jsonld", "trafilatura"], min_length=1)
    boilerplate: list[Name] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_patterns(self):
        check_regexes(self.boilerplate + [v for k, v in self.model_dump().items()
                                        if k.endswith("_regex") and v is not None])
        return self


class Source(Section):
    name: Name
    base_url: Name
    priority: Count = 1
    stage: Literal["pilot", "regional", "federal"]
    enabled: bool = False
    render: Literal["static", "js"] = "static"
    difficulty: str = ""
    timezone: Name = "Asia/Yekaterinburg"
    archive_method: str = ""
    status_note: str = ""
    ai_optout_override: bool = False
    ai_optout_override_note: str = ""
    discovery: DiscoverySettings
    extract: SourceExtract = Field(default_factory=SourceExtract)

    @model_validator(mode="after")
    def check_source(self):
        url = urlsplit(self.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("base_url должен быть полным HTTP(S)-адресом")
        check_zone(self.timezone)
        if self.enabled:
            self.discovery.validate_entries(self.render)
        return self


class Sources(Section):
    sources: dict[Name, Source] = Field(min_length=1)


class KeywordGroup(Section):
    id: Name
    label: Name
    weight: Nonnegative
    patterns: list[Name] = Field(min_length=1)
    require_context: Name | None = None


class Keywords(Section):
    threshold: Nonnegative = 1
    groups: list[KeywordGroup] = Field(min_length=1)
    exclude_patterns: list[Name] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_groups(self):
        if len({group.id for group in self.groups}) != len(self.groups):
            raise ValueError("идентификаторы групп должны быть уникальны")
        check_regexes(self.exclude_patterns)
        for group in self.groups:
            check_regexes(group.patterns + ([group.require_context] if group.require_context else []))
        return self


class Topic(Section):
    id: Name
    name: Name
    keywords: list[Name]


class Sentiment(Section):
    labels: list[Literal["positive", "negative", "neutral"]]
    weights: dict[Literal["title", "lead", "context"], Nonnegative]
    min_evidence: Nonnegative
    threshold: Ratio
    positive: list[Name]
    negative: list[Name]


class Taxonomy(Section):
    mode: Literal["multi_label"] = "multi_label"
    max_labels: Count = 3
    min_score: Nonnegative = 2
    relative_score: Ratio = 0.35
    fallback_topic: Name = "other"
    topics: list[Topic] = Field(min_length=1)
    sentiment: Sentiment

    @model_validator(mode="after")
    def check_topics(self):
        ids = {topic.id for topic in self.topics}
        if len(ids) != len(self.topics) or len({topic.name for topic in self.topics}) != len(self.topics):
            raise ValueError("идентификаторы и имена тем должны быть уникальны")
        if self.fallback_topic not in ids:
            raise ValueError("fallback_topic должен ссылаться на существующую тему")
        terms = self.sentiment.positive + self.sentiment.negative
        terms += [term for topic in self.topics for term in topic.keywords]
        check_regexes([term[3:] for term in terms if term.startswith("re:")])
        return self


def validate_config(data: dict, model: type[Section], filename) -> dict:
    try:
        model.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"{filename}: {e}") from e
    # Потребители используют собственные значения по умолчанию и ожидают исходный YAML.
    return data
