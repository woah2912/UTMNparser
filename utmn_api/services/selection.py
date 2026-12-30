from datetime import datetime

from ..contracts import Counts, Day, Group, Result, Summary
from ..repositories import articles


def increment(group: Counts, tone):
    group.total += 1
    setattr(group, tone, getattr(group, tone) + 1)


def ranked(groups):
    return sorted(groups.values(), key=lambda g: (-g.total, g.name.casefold()))


def select(db, filters, zone):
    # Excluding a publication also excludes its exact copies within this selection.
    excluded = set(filters.excluded)
    by_hash = {}
    hidden = set()
    copies = 0
    for row in articles.select_rows(db, filters, zone):
        key = row["text_hash"] or row["id"]
        if row["id"] in excluded:
            hidden.add(key)
        if key in by_hash:
            copies += 1
        else:
            by_hash[key] = row
    items = {}
    for key, row in by_hash.items():
        if key not in hidden:
            items[row["id"]] = dict(row, topics=[], objects={}, title=articles.clean(row["title"]),
                                    lead=articles.clean(row["lead"]))
    articles.enrich(db, items)
    for item in items.values():
        item["main_role"] = item["objects"].get(filters.single_object, (None, None))[1]
    return list(items.values()), copies, len(hidden)


def summarize(rows, copies, excluded, zone):
    totals = Counts()
    days, sources, topics, objects = {}, {}, {}, {}
    for item in rows:
        day = datetime.fromisoformat(item["published_at"]).astimezone(zone).date()
        tone, source = item["sentiment"], item["source"]
        daily = days.setdefault(day, Day(day=day))
        if source not in daily.sources:
            daily.sources.append(source)
        outlet = sources.setdefault(source, Group(id=source, name=item["source_name"]))
        for group in (totals, daily, outlet):
            increment(group, tone)
        for topic in item["topics"]:
            increment(topics.setdefault(topic, Group(id=topic, name=topic)), tone)
        for key, (name, role) in item["objects"].items():
            obj = objects.setdefault(key, Group(id=key, name=name))
            increment(obj, tone)
            obj.main += role == "да"
            obj.evaluated += role is not None
    return Summary(**totals.model_dump(), sentiment_scope="publication", copies=copies, excluded=excluded,
                   days=[days[d] for d in sorted(days)], sources=ranked(sources),
                   topics=ranked(topics), objects=ranked(objects))


def search(db, filters, zone):
    rows, copies, excluded = select(db, filters, zone)
    summary = summarize(rows, copies, excluded, zone)
    if filters.order == "asc":
        rows.reverse()
    offset = (filters.page - 1) * filters.size
    return Result(items=rows[offset:offset + filters.size], page=filters.page, size=filters.size, summary=summary)
