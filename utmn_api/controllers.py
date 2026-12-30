"""HTTP handlers for the staff interface and OpenAPI clients."""
import json
from datetime import datetime

from fastapi import Depends, HTTPException, Query, Request, Response

from .accounts import require_user, session_user
from .contracts import (ArchiveEntry, ArchivePage, Article, ArticleLink, Catalog, NewObject, ObjectInfo,
                        Result, SavedReport, Search, Selection, User)
from .database import VERSION, connect
from .repositories import archive, articles, catalog
from .services import selection
from .services.document import build_report

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def health(request: Request) -> dict:
    with connect(request.app.state.path) as db:
        db.execute("SELECT id FROM articles LIMIT 1")
    return {"status": "ok", "schema_version": VERSION}


def metadata(request: Request) -> Catalog:
    with connect(request.app.state.path) as db:
        return catalog.catalog(db, request.app.state.zone)


def add_object(data: NewObject, request: Request) -> ObjectInfo:
    with connect(request.app.state.path, write=True) as db:
        obj = catalog.create_object(db, data)
        if not obj:
            raise HTTPException(409, "Объект с таким названием уже есть")
        return obj


def article(article_id: str, request: Request, object_id: str | None = None) -> Article:
    with connect(request.app.state.path) as db:
        item = articles.detail(db, article_id, object_id)
        if item is None:
            raise HTTPException(404, "Публикация не найдена")
        return Article.model_validate(item)


def _object_names(db, filters):
    if not filters.object_ids:
        return "Все публикации"
    names = [name for name, in db.execute("""
        SELECT name FROM objects WHERE id IN (SELECT value FROM json_each(?)) ORDER BY name, id
    """, (json.dumps(filters.object_ids),))]
    if len(names) != len(filters.object_ids):
        raise HTTPException(422, "Выбранный объект не найден. Обновите список объектов.")
    return ", ".join(names)


def report(filters: Search, request: Request) -> Result:
    with connect(request.app.state.path) as db:
        _object_names(db, filters)
        return selection.search(db, filters, request.app.state.zone)


def _selection(db, filters, zone):
    name = _object_names(db, filters)
    rows, copies, excluded = selection.select(db, filters, zone)
    if not rows:
        raise HTTPException(422, "В выборке нет публикаций")
    summary = selection.summarize(rows, copies, excluded, zone)
    sources = [row["name"] for row in db.execute("SELECT id,name FROM sources") if row["id"] in filters.sources]
    return rows, summary, sources, name


def _document(filters, summary, name, sources, day):
    content = build_report(filters, summary, name, sources, day)
    return Response(content, media_type=DOCX,
                    headers={"Content-Disposition": f'attachment; filename="UTMN-{filters.date_to}.docx"'})


def export(filters: Selection, request: Request) -> Response:
    zone = request.app.state.zone
    with connect(request.app.state.path) as db:
        _, summary, sources, name = _selection(db, filters, zone)
    return _document(filters, summary, name, sources, datetime.now(zone).date())


def save_report(filters: Selection, request: Request, user: User = Depends(require_user)) -> ArchiveEntry:
    zone = request.app.state.zone
    with connect(request.app.state.path, write=True) as db:
        rows, summary, sources, _ = _selection(db, filters, zone)
        return archive.save(db, user, filters, datetime.now(zone), summary, sources, (r["id"] for r in rows))


def history(request: Request, user: User = Depends(require_user), page: int = Query(1, ge=1, le=1000000),
            size: int = Query(20, ge=1, le=100), author_id: int | None = Query(None, gt=0, le=2**63-1)) -> ArchivePage:
    if author_id is not None and user.role != "admin" and author_id != user.id:
        raise HTTPException(403, "Фильтр по сотрудникам доступен администратору")
    with connect(request.app.state.path) as db:
        return archive.entries(db, user, page, size, author_id)


def saved_report(report_id: int, request: Request, user: User = Depends(require_user)) -> SavedReport:
    with connect(request.app.state.path) as db:
        saved = archive.load(db, user, report_id)
        if not saved:
            raise HTTPException(404, "Отчёт не найден")
        return saved


def delete_report(report_id: int, request: Request, created_at: datetime | None = None):
    with connect(request.app.state.path, write=True) as db:
        user = session_user(db, request)
        if not user:
            raise HTTPException(401, "Войдите в систему")
        if not archive.delete(db, user, report_id, created_at.isoformat() if created_at else None):
            raise HTTPException(404, "Отчёт не найден или уже удалён")


def saved_articles(request: Request, saved: SavedReport = Depends(saved_report),
                   page: int = Query(1, ge=1, le=1000000),
                   size: int = Query(20, ge=1, le=100)) -> list[ArticleLink]:
    with connect(request.app.state.path) as db:
        return archive.links(db, saved.author.id, saved.id, page, size)


def saved_export(saved: SavedReport = Depends(saved_report)) -> Response:
    return _document(saved.filters, saved.summary, saved.object_name, saved.source_names, saved.created_at.date())
