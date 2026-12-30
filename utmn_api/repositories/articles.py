import json
from datetime import datetime, time, timedelta, timezone
from html import unescape

from ..contracts import Selection


def clean(text):
    return unescape(unescape(text or "")).replace("\xa0", " ").strip()


def normalize(text):
    return " ".join(clean(text).casefold().replace("ё", "е").split())


def select_rows(db, filters: Selection, zone):
    start = datetime.combine(filters.date_from, time.min, zone)
    end = datetime.combine(filters.date_to + timedelta(days=1), time.min, zone)
    conditions = ["julianday(a.published_at)>=julianday(?)", "julianday(a.published_at)<julianday(?)"]
    # SQLite cannot parse historical UTC offsets that include seconds.
    params = [bound.astimezone(timezone.utc).isoformat() for bound in (start, end)]
    if filters.sources:
        conditions.append("a.source IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(filters.sources))
    if filters.topic:
        conditions.append("""EXISTS (SELECT 1 FROM article_topics t WHERE t.article_id=a.id
                             AND t.topic=? AND t.position IS NOT NULL)""")
        params.append(filters.topic)
    if filters.sentiment:
        conditions.append("coalesce(a.sentiment,'unknown')=?")
        params.append(filters.sentiment)
    if filters.object_ids:
        role = ""
        params.append(json.dumps(filters.object_ids))
        if filters.main_role:
            role = "AND coalesce(m.object_main_role,'unknown')=?"
            params.append(filters.main_role)
        mentions = f"""FROM mentions m WHERE m.article_id=a.id
                       AND m.object_id IN (SELECT value FROM json_each(?)) {role}"""
        if filters.object_match == "all" and len(filters.object_ids) > 1:
            conditions.append(f"(SELECT COUNT(DISTINCT m.object_id) {mentions}) = ?")
            params.append(len(filters.object_ids))
        else:
            conditions.append(f"EXISTS (SELECT 1 {mentions})")
    words = [normalize(word) for word in filters.q.split(",") if word.strip()]
    if words:
        def matches(value):
            haystack = normalize(value)
            check = all if filters.match == "all" else any
            return check(word in haystack for word in words)

        db.create_function("matches", 1, matches)
        expr = "a.title" if filters.title_only else "a.title || ' ' || ifnull(a.subtitle,'') || ' ' || a.lead || ' ' || a.text"
        conditions.append(f"matches({expr})")
    return db.execute(f"""
        SELECT a.id, a.title, a.source, s.name source_name, a.published_at, a.text_hash,
               coalesce(a.sentiment,'unknown') sentiment, substr(a.lead,1,400) lead
        FROM articles a JOIN sources s ON s.id=a.source
        WHERE {' AND '.join(conditions)}
        ORDER BY julianday(a.published_at) DESC, a.id
    """, params)


def enrich(db, articles):
    ids = json.dumps(list(articles))
    for row in db.execute("""
        SELECT article_id,topic FROM article_topics WHERE position IS NOT NULL
        AND article_id IN (SELECT value FROM json_each(?)) ORDER BY position
    """, (ids,)):
        articles[row["article_id"]]["topics"].append(row["topic"])
    for article_id, object_id, name, role in db.execute("""
        SELECT article_id,object_id,o.name,max(m.object_main_role)
        FROM mentions m JOIN objects o ON o.id=m.object_id
        WHERE article_id IN (SELECT value FROM json_each(?)) GROUP BY article_id,object_id
    """, (ids,)):
        articles[article_id]["objects"][object_id] = (name, role)


def detail(db, article_id, object_id):
    row = db.execute("""
        SELECT a.*, s.name AS source_name FROM articles a JOIN sources s ON s.id=a.source WHERE a.id=?
    """, (article_id,)).fetchone()
    if not row:
        return None
    item = dict(row, topics=[], objects={})
    enrich(db, {article_id: item})
    item["sentiment"] = item["sentiment"] or "unknown"
    item["main_role"] = item["objects"].get(object_id, (None, None))[1]
    for field in ("title", "subtitle", "lead", "text"):
        item[field] = clean(item[field])
    item["mentions"] = [dict(m, context=clean(m["context"])) for m in db.execute("""
        SELECT DISTINCT o.name,m.context,m.object_main_role FROM mentions m
        JOIN objects o ON o.id=m.object_id WHERE article_id=? ORDER BY o.name
    """, (article_id,))]
    return item
