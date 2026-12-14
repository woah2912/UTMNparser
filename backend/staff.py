"""Staff workspace for selecting publications, managing objects and drafting reports."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .staff_report import LOCAL_ZONE, build_report
from .store import DuplicateObject, UNIVERSITY, UnknownObject


ASSETS = Path(__file__).with_name('staff')
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
SUMMARY_FIELDS = (
    'id', 'url', 'title', 'lead', 'source', 'source_name', 'published_at', 'topic',
    'topic_primary', 'topic_candidates', 'sentiment', 'sentiment_prediction', 'review_state',
)
Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]


class StaffObject(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: Term
    role: Literal['university', 'organization', 'person', 'project', 'other']
    variants: list[Term] = Field(default_factory=list, max_length=30)

    @field_validator('name')
    @classmethod
    def collapse_name(cls, name):
        return ' '.join(name.split())

    def unique_variants(self):
        seen = {self.name.casefold()}
        result = []
        for variant in self.variants:
            display = ' '.join(variant.split())
            key = display.casefold()
            if key not in seen:
                seen.add(key)
                result.append(display)
        return result


class Filters(BaseModel):
    model_config = ConfigDict(extra='forbid')

    object_id: str = Field(default='', max_length=64)
    q: str = Field(default='', max_length=500)
    sources: list[Annotated[str, StringConstraints(min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=50)
    sentiment: Literal['', 'positive', 'neutral', 'negative'] = ''
    review: Literal['', 'needs_review', 'predicted', 'confirmed', 'pending'] = ''
    date_from: dt.date | None = None
    date_to: dt.date | None = None


class ReportSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')

    filters: Filters = Field(default_factory=Filters)
    excluded: list[Annotated[str, StringConstraints(max_length=150)]] = Field(
        default_factory=list, max_length=10000)


def period_bounds(date_from, date_to):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail='Дата начала позже даты окончания.')
    start = dt.datetime.combine(date_from, dt.time.min, LOCAL_ZONE).timestamp() if date_from else None
    end = (dt.datetime.combine(date_to + dt.timedelta(days=1), dt.time.min, LOCAL_ZONE).timestamp()
           if date_to and date_to < dt.date.max else None)
    return start, end


def _search(database, filters, page=1, page_size=None):
    start, end = period_bounds(filters.date_from, filters.date_to)
    try:
        return database.search(
            filters.q.strip(), page=page, page_size=page_size, object_id=filters.object_id,
            sources=filters.sources, sentiment=filters.sentiment, review=filters.review,
            published_from=start, published_before=end,
        )
    except UnknownObject:
        raise HTTPException(status_code=404, detail='Объект мониторинга не найден.') from None


def _selected(database, selection):
    found = _search(database, selection.filters)
    excluded = set(selection.excluded)
    remaining = [row for row in found['items'] if row['id'] not in excluded]
    seen = set()
    items = []
    for row in remaining:
        signature = row.get('text_hash')
        if signature and signature in seen:
            continue
        seen.add(signature)
        items.append(row)
    found['excluded_count'] = found['total'] - len(remaining)
    found['copy_count'] = len(remaining) - len(items)
    return found, items


def _summary(items):
    return [{field: row.get(field) for field in SUMMARY_FIELDS} for row in items]


def staff_router(database, can_edit):
    router = APIRouter()

    @router.get('/staff', include_in_schema=False)
    def workspace():
        return FileResponse(ASSETS / 'index.html', media_type='text/html')

    @router.get('/staff/styles.css', include_in_schema=False)
    def styles():
        return FileResponse(ASSETS / 'styles.css', media_type='text/css')

    @router.get('/staff/workspace.js', include_in_schema=False)
    def script():
        return FileResponse(ASSETS / 'workspace.js', media_type='text/javascript')

    @router.get('/api/staff/options')
    def options(request: Request):
        return {'objects': database.list_objects(), 'sources': database.status()['sources'],
                'can_edit': can_edit(request)}

    def save(obj, request, object_id=None):
        if not can_edit(request):
            raise HTTPException(status_code=403, detail='Изменения доступны с локального интерфейса.')
        if object_id == UNIVERSITY:
            raise HTTPException(status_code=409, detail='ТюмГУ — встроенный объект мониторинга.')
        try:
            return database.save_object(obj.name, obj.role, obj.unique_variants(), object_id)
        except DuplicateObject:
            raise HTTPException(status_code=409, detail='Объект с таким названием уже существует.') from None
        except UnknownObject:
            raise HTTPException(status_code=404, detail='Объект мониторинга не найден.') from None

    @router.post('/api/staff/objects', status_code=201)
    def create_object(obj: StaffObject, request: Request):
        return save(obj, request)

    @router.put('/api/staff/objects/{object_id}')
    def update_object(object_id: str, obj: StaffObject, request: Request):
        return save(obj, request, object_id)

    @router.post('/api/staff/publications')
    def publications(filters: Filters, page: Annotated[int, Query(ge=1, le=1_000_000)] = 1):
        result = _search(database, filters, page, 20)
        result['items'] = _summary(result['items'])
        return result

    @router.post('/api/staff/report/preview')
    def preview(selection: ReportSelection, page: Annotated[int, Query(ge=1, le=1_000_000)] = 1):
        found, items = _selected(database, selection)
        start = (page - 1) * 20
        return {'total': len(items), 'page': page, 'page_size': 20, 'matched': found['total'],
                'items': _summary(items[start:start+20])}

    @router.post('/api/staff/report')
    def export(selection: ReportSelection):
        found, items = _selected(database, selection)
        if not items:
            raise HTTPException(status_code=400, detail='В отчёте нет публикаций.')
        source_names = {row['source']: row['source_name'] for row in database.status()['sources']}
        generated_on = dt.datetime.now(LOCAL_ZONE).date()
        filename = f"utmn-media-report-{generated_on}.docx"
        return Response(build_report(found, items, selection, source_names, generated_on), media_type=DOCX,
                        headers={'Content-Disposition': f'attachment; filename="{filename}"'})

    return router
