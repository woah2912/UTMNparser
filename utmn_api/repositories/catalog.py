from datetime import datetime
from uuid import uuid4

from utmn_db.database import Database, variant_matcher

from ..contracts import Catalog, NewObject, ObjectInfo


def objects(db):
    result = []
    for row in db.execute("""
        SELECT o.*, count(DISTINCT m.article_id) AS count FROM objects o
        LEFT JOIN mentions m ON m.object_id=o.id GROUP BY o.id ORDER BY count DESC, o.name
    """):
        variants = [item[0] for item in db.execute(
            "SELECT variant FROM object_variants WHERE object_id=? ORDER BY id", (row["id"],))]
        result.append(ObjectInfo(**row, variants=variants))
    return result


def catalog(db, zone):
    sources = db.execute("""
        SELECT s.id,s.name,s.active,c.last_successful_date,count(a.id) AS count FROM sources s
        LEFT JOIN checkpoints c ON c.source=s.id
        LEFT JOIN articles a ON a.source=s.id GROUP BY s.id ORDER BY count DESC,s.name
    """)
    dates = db.execute("""
        SELECT (SELECT published_at FROM articles ORDER BY julianday(published_at) LIMIT 1),
               (SELECT published_at FROM articles ORDER BY julianday(published_at) DESC LIMIT 1)
    """).fetchone()
    bounds = [datetime.fromisoformat(value).astimezone(zone).date() if value else None for value in dates]
    topics = db.execute("SELECT DISTINCT topic FROM article_topics WHERE position IS NOT NULL ORDER BY topic")
    return Catalog(objects=objects(db), sources=[dict(row) for row in sources], topics=[r[0] for r in topics],
                   first=bounds[0], last=bounds[1], today=datetime.now(zone).date())


def create_object(db, data: NewObject):
    if any(row[0].casefold() == data.name.casefold() for row in db.execute("SELECT name FROM objects")):
        return None
    key = uuid4().hex
    variants = {v.casefold(): v for v in [data.name, *data.variants]}.values()
    db.execute("INSERT INTO objects(id,name,role) VALUES(?,?,?)", (key, data.name, data.role))
    db.executemany("INSERT INTO object_variants(object_id,variant) VALUES(?,?)",
                   ((key, variant) for variant in variants))
    matcher = variant_matcher(variants)
    for article in db.execute("SELECT id,title,subtitle,lead,text FROM articles"):
        Database.replace_mentions(db, article, key, matcher)
    return next(obj for obj in objects(db) if obj.id == key)
