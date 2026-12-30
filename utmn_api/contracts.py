"""Параметры выборки и представления API v1."""
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_validator

Tone = Literal["positive", "neutral", "negative", "unknown"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160, pattern=r"^[^\x00-\x1f]+$")]


Role = Literal["admin", "user"]
Username = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z0-9._-]{3,48}$")]
Password = Annotated[SecretStr, Field(min_length=12, max_length=256)]


class AccountInput(BaseModel):
    # Passwords must keep leading and trailing spaces.
    model_config = ConfigDict(extra="forbid")

    @field_validator("password", check_fields=False)
    @classmethod
    def validate_password(cls, value):
        if value is not None and not value.get_secret_value().strip():
            raise ValueError("Введите пароль")
        return value


class Login(AccountInput):
    username: Username
    password: Annotated[SecretStr, Field(min_length=1, max_length=256)]


class Setup(AccountInput):
    username: Username
    name: Name
    password: Password


class NewUser(Setup):
    role: Role = "user"


class EditUser(AccountInput):
    role: Role
    active: bool = Field(strict=True)
    password: Password | None = None


class ChangePassword(AccountInput):
    current: Annotated[SecretStr, Field(min_length=1, max_length=256)]
    password: Password


class User(BaseModel):
    id: int
    name: str
    username: str
    role: Role
    active: bool
    last_login: int | None


class Session(BaseModel):
    user: User | None
    setup: bool


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewObject(Input):
    name: Name
    role: Literal["organization", "person", "department", "project"]
    variants: list[Name] = Field(default_factory=list, max_length=30)


ObjectID = Annotated[str, StringConstraints(min_length=1, max_length=80)]


class Selection(Input):
    title: Name = "Отчёт о медиамониторинге"
    object_ids: list[ObjectID] = Field(default_factory=list)
    object_match: Literal["any", "all"] = Field(
        default="any", description="В публикации упомянут хотя бы один (any) или каждый (all) выбранный объект."
    )
    main_role: Literal["да", "нет", "unknown"] | None = None
    sentiment: Tone | None = None
    topic: str | None = Field(default=None, max_length=160)
    sources: list[str] = Field(default_factory=list, max_length=100)
    q: str = Field(default="", max_length=300)
    match: Literal["any", "all"] = "any"
    title_only: bool = False
    date_from: date
    date_to: date
    excluded: list[str] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="before")
    @classmethod
    def single_object_compatibility(cls, data):
        if isinstance(data, dict) and "object_id" in data and "object_ids" not in data:
            data = data.copy()
            single = data.pop("object_id")
            data["object_ids"] = [] if single is None else [single]
        return data

    @field_validator("object_ids")
    @classmethod
    def unique_objects(cls, values):
        return list(dict.fromkeys(values))

    @property
    def single_object(self):
        return self.object_ids[0] if len(self.object_ids) == 1 else None

    @model_validator(mode="after")
    def check_selection(self):
        if self.date_from > self.date_to:
            raise ValueError("Начало периода позже окончания")
        if self.date_from.year < 1900 or self.date_to.year > 2100:
            raise ValueError("Укажите годы с 1900 по 2100")
        if self.main_role and not self.object_ids:
            raise ValueError("Для фильтра по роли выберите объект")
        return self


class Search(Selection):
    page: int = Field(default=1, ge=1, le=1000000)
    size: int = Field(default=20, ge=1, le=100)
    order: Literal["desc", "asc"] = "desc"


class ObjectInfo(BaseModel):
    id: str
    name: str
    role: str
    variants: list[str]
    count: int


class Source(BaseModel):
    id: str
    name: str
    active: bool
    count: int
    last_successful_date: date | None


class Catalog(BaseModel):
    objects: list[ObjectInfo]
    sources: list[Source]
    topics: list[str]
    first: date | None
    last: date | None
    today: date


class Publication(BaseModel):
    id: str
    title: str
    published_at: datetime
    source: str
    source_name: str
    topics: list[str]
    sentiment: Tone
    main_role: Literal["да", "нет"] | None
    lead: str


class Mention(BaseModel):
    name: str
    context: str
    object_main_role: str | None


class Article(Publication):
    url: str
    subtitle: str | None
    text: str
    mentions: list[Mention]


class Counts(BaseModel):
    total: int = 0
    positive: int = 0
    neutral: int = 0
    negative: int = 0
    unknown: int = 0


class Group(Counts):
    name: str
    id: str
    main: int = 0
    evaluated: int = 0


class Day(Counts):
    day: date
    sources: list[str] = Field(default_factory=list)


class Summary(Counts):
    # Saved summaries from v16 have no scope and refer to the university.
    sentiment_scope: Literal["utmn", "publication"] = "utmn"
    copies: int
    excluded: int
    days: list[Day]
    objects: list[Group]
    sources: list[Group]
    topics: list[Group]


class Result(BaseModel):
    items: list[Publication]
    summary: Summary
    page: int
    size: int


class ReportAuthor(BaseModel):
    id: int
    name: str
    username: str


class ArchiveEntry(BaseModel):
    id: int
    author: ReportAuthor
    title: str
    date_from: date
    date_to: date
    created_at: datetime
    total: int


class ArchivePage(BaseModel):
    items: list[ArchiveEntry]
    has_next: bool
    authors: list[ReportAuthor] | None = None


class SavedReport(BaseModel):
    id: int
    author: ReportAuthor
    created_at: datetime
    filters: Selection
    object_name: str
    source_names: list[str]
    summary: Summary


class ArticleLink(BaseModel):
    id: str
    title: str
    source_name: str
    published_at: datetime
    url: str
