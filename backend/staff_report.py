"""Build the staff DOCX from the publication selection."""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from io import BytesIO
from textwrap import fill
from threading import Lock
from zoneinfo import ZoneInfo

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator


LOCAL_ZONE = ZoneInfo('Asia/Yekaterinburg')
TONES = {
    'positive': ('Позитивные', '#3576BA'),
    'neutral': ('Нейтральные', '#858E9D'),
    'negative': ('Негативные', '#C8444E'),
    'needs_review': ('Требуют проверки', '#D79D43'),
    'unknown': ('Без оценки', '#BCCADB'),
}
REVIEW_FILTERS = {
    'confirmed': 'Подтверждена сотрудником', 'predicted': 'Есть прогноз',
    'needs_review': 'Требует проверки', 'pending': 'Ожидает анализа',
}
CHART_LOCK = Lock()


def _text(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(value))


def _tone(row):
    if row['sentiment']:
        return row['sentiment']
    if row['review_state'] == 'needs_review':
        return 'needs_review'
    forecast = row.get('sentiment_prediction') or {}
    return forecast.get('sentiment') or 'unknown'


def _topic(row):
    return row.get('topic_primary') or next(iter(
        row.get('topic') or row.get('topic_candidates') or ['Без темы']), 'Без темы')


def _rank(counts):
    return sorted(counts, key=lambda name: (-counts[name], name.casefold()))


def _date(value):
    return value.strftime('%d.%m.%Y')


def _series(days, since, until):
    span = (until - since).days
    if span < 14:
        width = 1
        group = 'дням'
    elif span <= 112:
        width = 7
        group = 'неделям'
    else:
        width = None

    if width:
        step = dt.timedelta(days=width)
        start = since - dt.timedelta(days=since.weekday()) if width == 7 else since
        bins = [start + dt.timedelta(days=offset)
                for offset in range(0, (until - start).days + 1, width)]
        counts = defaultdict(Counter)
        for day, breakdown in days.items():
            counts[start + ((day - start).days // width) * step].update(breakdown)
        return [max(day, since).strftime('%d.%m') for day in bins], [counts[day] for day in bins], group

    if span <= 730:
        first, last = since.year * 12 + since.month - 1, until.year * 12 + until.month - 1
        counts = defaultdict(Counter)
        for day, breakdown in days.items():
            counts[day.year * 12 + day.month - 1].update(breakdown)
        bins = range(first, last + 1)
        labels = [f'{key % 12 + 1:02d}.{key // 12}' for key in bins]
        return labels, [counts[key] for key in bins], 'месяцам'

    step = max(1, (until.year - since.year) // 24 + 1)
    counts = defaultdict(Counter)
    for day, breakdown in days.items():
        counts[(day.year - since.year) // step].update(breakdown)
    bins = list(range(since.year, until.year + 1, step))
    labels = [str(year) if step == 1 else f'{year}–{min(year + step - 1, until.year)}' for year in bins]
    return labels, [counts[index] for index in range(len(bins))], 'годам' if step == 1 else 'группам лет'


def _chart(document, figure, caption):
    stream = BytesIO()
    figure.savefig(stream, format='png', dpi=180, facecolor='white')
    stream.seek(0)
    picture = document.add_picture(stream, width=Cm(17))
    picture._inline.docPr.set('descr', caption)
    paragraph = document.paragraphs[-1]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.keep_with_next = True
    label = document.add_paragraph(caption, style='Caption')
    label.alignment = WD_ALIGN_PARAGRAPH.CENTER


def _timeline(document, days, since, until):
    labels, counts, group = _series(days, since, until)
    figure = Figure(figsize=(6.7, 2.65), layout='constrained')
    axis = figure.subplots()
    positions = range(len(labels))
    bottom = [0] * len(labels)
    for key, (title, color) in TONES.items():
        amounts = [count[key] for count in counts]
        if any(amounts):
            axis.bar(positions, amounts, bottom=bottom, color=color, label=title, width=.75)
            bottom = [prior + amount for prior, amount in zip(bottom, amounts)]
    axis.set_xticks(positions, labels, fontsize=8, rotation=40 if len(labels) > 8 else 0)
    axis.set_ylabel('Публикации', fontsize=9)
    axis.yaxis.set_major_locator(MaxNLocator(integer=True))
    axis.set_axisbelow(True)
    axis.grid(axis='y', color='#E1E7EF')
    axis.legend(loc='lower center', bbox_to_anchor=(.5, 1.01), ncols=3, fontsize=8, frameon=False)
    _chart(document, figure, f'Рисунок 1. Публикации по {group} с разбивкой по тональности')


def _bars(document, ranking, counts, caption):
    names = ranking[:10]
    figure = Figure(figsize=(6.7, max(1.4, .34 * len(names) + .42)), layout='constrained')
    axis = figure.subplots()
    positions = range(len(names))
    amounts = [counts[name] for name in names]
    bars = axis.barh(positions, amounts, color='#3576BA', height=.66)
    axis.set_yticks(positions, [fill(_text(name), 34) for name in names], fontsize=8)
    axis.invert_yaxis()
    axis.set_xlim(0, max(amounts) * 1.15)
    axis.set_xticks([])
    axis.spines[['left', 'right', 'top', 'bottom']].set_visible(False)
    axis.tick_params(axis='y', length=0)
    axis.bar_label(bars, padding=4, fontsize=8)
    _chart(document, figure, caption)


def _table(document, headers, rows, widths, number_columns=()):
    table = document.add_table(rows=1, cols=len(headers))
    table.style = 'Table Grid'
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = Cm(width)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement('w:tblHeader'))
    for index, values in enumerate((headers, *rows)):
        cells = table.rows[0].cells if index == 0 else table.add_row().cells
        for col, (cell, value) in enumerate(zip(cells, values)):
            cell.width = Cm(widths[col])
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.space_before = Pt(2)
            paragraph.paragraph_format.space_after = Pt(2)
            if col in number_columns:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = paragraph.add_run(_text(value))
            if index == 0:
                paragraph.paragraph_format.keep_with_next = True
                run.bold = True
                shade = OxmlElement('w:shd')
                shade.set(qn('w:fill'), 'E8EFF8')
                cell._tc.get_or_add_tcPr().append(shade)


def build_report(found, items, selection, source_names, generated_on):
    filters = selection.filters
    days = defaultdict(Counter)
    tones = Counter()
    topics, negative_topics = Counter(), Counter()
    sources, negative_sources = Counter(), Counter()
    for row in items:
        day = dt.datetime.fromisoformat(row['published_at']).astimezone(LOCAL_ZONE).date()
        tone, topic, source = _tone(row), _topic(row), row['source_name']
        days[day][tone] += 1
        tones[tone] += 1
        topics[topic] += 1
        sources[source] += 1
        if tone == 'negative':
            negative_topics[topic] += 1
            negative_sources[source] += 1

    document = Document()
    section = document.sections[0]
    section.left_margin = section.right_margin = Cm(2)
    section.top_margin = section.bottom_margin = Cm(2)
    for name in ('Normal', 'Title', 'Heading 1', 'Caption', 'List Bullet'):
        document.styles[name].font.name = 'Calibri'
    normal = document.styles['Normal']
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.06
    for name, size in (('Title', 22), ('Heading 1', 14)):
        style = document.styles[name]
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string('104281')
        style.paragraph_format.keep_with_next = True
    document.styles['Title'].font.bold = True
    for border in document.styles['Title'].element.xpath('./w:pPr/w:pBdr/w:bottom'):
        border.set(qn('w:val'), 'nil')

    document.core_properties.title = 'Отчёт о медиамониторинге'
    document.add_heading(document.core_properties.title, 0)
    obj = found.get('object')
    object_name = obj['name'] if obj else 'Все публикации каталога'
    since, until = filters.date_from or min(days), filters.date_to or max(days)
    period = f'{_date(since)} – {_date(until)}'
    requested_period = 'Весь архив'
    if filters.date_from or filters.date_to:
        requested_period = ' – '.join(_date(day) if day else '…' for day in (filters.date_from, filters.date_to))
    document.add_paragraph(_text(f'{object_name}, {period}'))
    document.add_paragraph(f'Управление стратегических коммуникаций ТюмГУ. Сформирован {_date(generated_on)}.',
                           style='Caption')

    document.add_heading('Выводы', level=1)
    document.add_paragraph(f'В отчёт вошло {len(items)} публикаций. Число источников — {len(sources)}.',
                           style='List Bullet')
    document.add_paragraph(
        f"По тональности: положительных — {tones['positive']}, нейтральных — {tones['neutral']}, "
        f"отрицательных — {tones['negative']}. Требуют проверки — {tones['needs_review']}. "
        f"Без оценки — {tones['unknown']}.", style='List Bullet')
    ranked_topics = _rank(topics)
    if top := next((name for name in ranked_topics if name != 'Без темы'), None):
        document.add_paragraph(_text(f'Самая частая тема — «{top}» ({topics[top]}).'), style='List Bullet')
    if negative_topics:
        top_negative = _rank(negative_topics)[0]
        if top_negative != 'Без темы':
            document.add_paragraph(_text(f'Больше всего отрицательных публикаций в теме «{top_negative}» '
                                         f'({negative_topics[top_negative]}).'), style='List Bullet')

    document.add_heading('Параметры запроса', level=1)
    chosen_sources = ', '.join(source_names.get(key, key) for key in filters.sources) or 'Все источники'
    _table(document, ('Параметр', 'Значение'), [
        ('Объект мониторинга', object_name),
        ('Контекст', filters.q.strip() or 'Без ограничения'),
        ('Период запроса', requested_period),
        ('Источники', chosen_sources),
        ('Фильтр тональности', TONES[filters.sentiment][0] if filters.sentiment else 'Любая'),
        ('Статус оценки', REVIEW_FILTERS.get(filters.review, 'Любой')),
    ], (5, 12))

    document.add_heading('Ключевые показатели', level=1)
    _table(document, ('Показатель', 'Значение'), [
        ('Найдено публикаций', found['total']),
        ('Включено в отчёт', len(items)),
        ('Исключено вручную', found['excluded_count']),
        ('Свернуто точных копий', found['copy_count']),
        ('Источников с публикациями в отчёте', len(sources)),
        *((title, tones[key]) for key, (title, _) in TONES.items()),
    ], (12, 5), (1,))

    with CHART_LOCK:
        document.add_heading('Динамика упоминаний', level=1)
        _timeline(document, days, since, until)

        document.add_heading('Тематика', level=1)
        document.add_paragraph('Для каждой публикации учитывается одна основная тема. Если она ещё '
                               'не назначена, используется первая доступная тема из карточки.')
        _bars(document, ranked_topics, topics, 'Рисунок 2. Наиболее частые темы')
        _table(document, ('Тема', 'Публикаций', 'Негативных'),
               [(name, topics[name], negative_topics[name]) for name in ranked_topics], (10, 3.5, 3.5), (1, 2))

        document.add_heading('Источники', level=1)
        ranked_sources = _rank(sources)
        _bars(document, ranked_sources, sources, 'Рисунок 3. Источники с наибольшим числом публикаций')
        _table(document, ('Источник', 'Публикаций', 'Негативных'),
               [(name, sources[name], negative_sources[name]) for name in ranked_sources], (10, 3.5, 3.5), (1, 2))

    content = BytesIO()
    document.save(content)
    return content.getvalue()
