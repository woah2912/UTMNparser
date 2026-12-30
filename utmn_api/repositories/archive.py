"""Saved selections are visible to their author and administrators."""
import json

from ..contracts import ArchiveEntry, ArchivePage, ArticleLink, ReportAuthor, SavedReport, Selection, Summary
from .articles import clean


def save(db, owner, filters, created_at, summary, source_names, article_ids):
    parameters = filters.model_dump(mode="json", exclude={"title", "object_ids", "date_from", "date_to"})
    parameters["source_names"] = source_names
    report_id = db.execute("""
        INSERT INTO reports(user_id, title, date_from, date_to, created_at, parameters, summary)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (owner.id, filters.title, filters.date_from.isoformat(), filters.date_to.isoformat(),
          created_at.isoformat(), json.dumps(parameters, ensure_ascii=False), summary.model_dump_json())).lastrowid
    db.executemany("INSERT INTO report_objects(report_id, object_id) VALUES (?, ?)",
                   ((report_id, object_id) for object_id in filters.object_ids))
    db.executemany("INSERT INTO report_articles(report_id, article_id) VALUES (?, ?)",
                   ((report_id, article_id) for article_id in article_ids))
    return ArchiveEntry(id=report_id, author=ReportAuthor.model_validate(owner, from_attributes=True),
                        title=filters.title, date_from=filters.date_from,
                        date_to=filters.date_to, created_at=created_at, total=summary.total)


def _author(row):
    return ReportAuthor(id=row["user_id"], name=row["name"], username=row["username"])


def entries(db, viewer, page, size, author_id):
    authors = None
    if viewer.role == "admin":
        authors = [ReportAuthor(**row) for row in db.execute(
            "SELECT id, name, username FROM users ORDER BY name, username"
        )]
    else:
        author_id = viewer.id
    condition = "WHERE r.user_id=?" if author_id is not None else ""
    params = (author_id,) if author_id is not None else ()
    rows = db.execute(f"""
        SELECT r.id, r.title, r.date_from, r.date_to, r.created_at, json_extract(r.summary, '$.total') AS total,
               r.user_id, u.name, u.username
        FROM reports r JOIN users u ON u.id=r.user_id
        {condition} ORDER BY r.id DESC LIMIT ? OFFSET ?
    """, (*params, size + 1, (page - 1) * size)).fetchall()
    return ArchivePage(items=[ArchiveEntry(**row, author=_author(row)) for row in rows[:size]],
                       has_next=len(rows) > size, authors=authors)


def load(db, viewer, report_id):
    row = db.execute("""
        SELECT r.*, u.name, u.username FROM reports r JOIN users u ON u.id=r.user_id
        WHERE r.id=? AND (r.user_id=? OR ?)
    """, (report_id, viewer.id, viewer.role == "admin")).fetchone()
    if not row:
        return None
    params = json.loads(row["parameters"])
    source_names = params.pop("source_names")
    objects = dict(db.execute("""
        SELECT o.id, o.name FROM report_objects ro JOIN objects o ON o.id=ro.object_id
        WHERE ro.report_id=? ORDER BY o.name, o.id
    """, (report_id,)))
    filters = Selection(**params, object_ids=list(objects), **{k: row[k] for k in ("title", "date_from", "date_to")})
    summary = Summary.model_validate_json(row["summary"])
    names = {g.id: g.name for g in summary.objects}
    name = ", ".join(names.get(key, value) for key, value in objects.items()) or "Все публикации"
    return SavedReport(id=report_id, author=_author(row), created_at=row["created_at"], filters=filters,
                       object_name=name, source_names=source_names, summary=summary)


def delete(db, viewer, report_id, created_at):
    # SQLite can reuse a deleted rowid. A stale archive page must not delete its replacement.
    result = db.execute("""
        DELETE FROM reports
        WHERE id=? AND (user_id=? OR ?) AND (? IS NULL OR created_at=?)
    """, (report_id, viewer.id, viewer.role == "admin", created_at, created_at))
    return result.rowcount == 1


def links(db, owner, report_id, page, size):
    rows = db.execute("""
        SELECT a.id, a.title, a.published_at, s.name AS source_name, a.url
        FROM reports r JOIN report_articles ra ON ra.report_id=r.id
        JOIN articles a ON a.id=ra.article_id JOIN sources s ON s.id=a.source
        WHERE r.id=? AND r.user_id=?
        ORDER BY julianday(a.published_at) DESC, a.id LIMIT ? OFFSET ?
    """, (report_id, owner, size, (page - 1) * size))
    return [ArticleLink(**dict(row, title=clean(row["title"]))) for row in rows]
