"""Build the staff DOCX from the publication selection."""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from io import BytesIO
from textwrap import fill
from threading import Lock

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from ..contracts import Selection, Summary


TONES = {
    'positive': ('Позитивные', '#3576BA'),
    'neutral': ('Нейтральные', '#858E9D'),
    'negative': ('Негативные', '#C8444E'),
    'unknown': ('Без оценки', '#BCCADB'),
}
CHART_LOCK = Lock()


def _text(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(value))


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



def build_report(filters: Selection, summary: Summary, object_name, source_names, today):
    days = {point.day: Counter({key: getattr(point, key) for key in TONES}) for point in summary.days}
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


    document.core_properties.title = _text(filters.title)
    document.add_heading(document.core_properties.title, 0)
    period = f'{_date(filters.date_from)} – {_date(filters.date_to)}'
    document.add_paragraph(_text(f'{object_name}, {period}'))
    document.add_paragraph(f'Управление стратегических коммуникаций ТюмГУ. Сформирован {_date(today)}.',
                           style='Caption')

    document.add_heading('Выводы', level=1)
    document.add_paragraph(f'За период в выборку вошло {summary.total} публикаций. '
                           f'Число источников — {len(summary.sources)}.')
    if summary.topics:
        top = summary.topics[0]
        document.add_paragraph(_text(f'Самая частая тема — «{top.name}» ({top.total}).'))
    peak = max(summary.days, key=lambda day: day.total)
    document.add_paragraph(f'Пик публикаций пришёлся на {_date(peak.day)}. За день вышло {peak.total} материалов.')

    document.add_heading('Параметры запроса', level=1)
    context = filters.q or 'Без ограничения'
    if filters.q:
        context += ' (все фразы' if filters.match == 'all' else ' (любая фраза'
        context += ', только заголовки)' if filters.title_only else ')'
    role = 'Без оценки' if filters.main_role == 'unknown' else filters.main_role or 'Любая'
    if len(filters.object_ids) > 1:
        condition = 'все выбранные вместе' if filters.object_match == 'all' else 'хотя бы один из выбранных'
        object_name = f'{object_name}\n{condition}'
    _table(document, ('Параметр', 'Значение'), [
        ('Объекты мониторинга' if len(filters.object_ids) > 1 else 'Объект мониторинга', object_name),
        ('Главная роль', role),
        ('Контекст', context),
        ('Период запроса', period),
        ('Тема', filters.topic or 'Все темы'),
        ('Источники', ', '.join(source_names) or 'Все источники'),
        ('Тональность публикации' if summary.sentiment_scope == 'publication' else 'Тональность к ТюмГУ',
         TONES[filters.sentiment][0] if filters.sentiment else 'Любая'),
    ], (5, 12))

    document.add_heading('Ключевые показатели', level=1)
    _table(document, ('Показатель', 'Значение'), [
        ('Включено в отчёт', summary.total),
        ('Исключено вручную', summary.excluded),
        ('Свёрнуто точных копий', summary.copies),
        ('Источников с публикациями', len(summary.sources)),
        *((title, getattr(summary, key)) for key, (title, _) in TONES.items()),
    ], (12, 5), (1,))

    with CHART_LOCK:
        document.add_heading('Динамика упоминаний', level=1)
        _timeline(document, days, filters.date_from, filters.date_to)
        for number, (title, label, groups) in enumerate((
            ('Тематика', 'Тема', summary.topics), ('Источники', 'Источник', summary.sources)
        ), 2):
            document.add_heading(title, level=1)
            if not groups:
                document.add_paragraph('Нет данных.')
                continue
            if label == 'Тема':
                document.add_paragraph('Одна публикация может относиться к нескольким темам.')
            counts = {g.name: g.total for g in groups}
            _bars(document, list(counts), counts, f'Рисунок {number}. {title} по числу публикаций')
            _table(document, (label, 'Публикаций', 'Негативных'),
                   [(g.name, g.total, g.negative) for g in groups], (10, 3.5, 3.5), (1, 2))

    content = BytesIO()
    document.save(content)
    return content.getvalue()
