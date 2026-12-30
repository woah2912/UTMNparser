import { amount, cap, date, esc, icon, names, objectMatchLabel, percent, source, toneBadge, tones } from './ui.js'
import { donut, drawChart, trendPanel, buckets } from './charts.js'
import * as forms from './forms.js'
import { api } from './api.js'
import { accountActions, initProfile, saveUser } from './accounts.js?v=3'
import { archiveActions, list as listReports, promptSave } from './archive.js?v=3'

const $ = (selector) => document.querySelector(selector)
const main = $('#screen')
const { modal } = forms
const notice = $('#notice')
let meta,
  filters,
  result,
  requestId = 0,
  noticeTimer
const state = { tab: 'overview', order: 'desc', page: 1, unit: 'week', metric: 'total', bars: false }
$('#create').insertAdjacentHTML('afterbegin', icon('plus', 19))

function notify(message) {
  const container = modal.open ? modal : document.body
  container.append(notice)
  notice.hidden = false
  notice.textContent = message
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => (notice.hidden = true), 4500)
}
modal.onclose = () => {
  notice.hidden = true
  document.body.append(notice)
}

function selectedObjects(ids) {
  return meta.objects.filter((o) => ids.includes(o.id))
}

function defaultTitle(ids) {
  if (!ids.length) return 'Все публикации'
  if (ids.length === 1 && ids[0] === 'utmn') return 'Упоминания ТюмГУ'
  const names = selectedObjects(ids).map((o) => o.id === 'utmn' ? 'ТюмГУ' : o.name)
  const title = 'Упоминания — ' + names.join(', ')
  return title.length <= 160 ? title : `Упоминания объектов (${ids.length})`
}

function defaults() {
  return {
    title: 'Упоминания ТюмГУ',
    object_ids: ['utmn'],
    object_match: 'any',
    date_from: meta.first || meta.today,
    date_to: meta.last || meta.today,
    sentiment: null,
    main_role: null,
    topic: null,
    q: '',
    match: 'any',
    title_only: false,
    sources: [],
    excluded: [],
  }
}

function resizePeriod() {
  const span = (Date.parse(filters.date_to) - Date.parse(filters.date_from)) / 86400000
  state.unit = span > 550 ? 'month' : span > 65 ? 'week' : 'day'
}

async function refresh(next = filters, page = 1, tab = state.tab) {
  const id = ++requestId
  main.setAttribute('aria-busy', 'true')
  try {
    const data = await api('reports', { ...next, page, size: 20, order: state.order })
    if (id !== requestId) return
    const resetPeriod = next.date_from !== filters.date_from || next.date_to !== filters.date_to
    filters = next
    state.page = page
    state.tab = tab
    if (resetPeriod) resizePeriod()
    result = data
    render()
  } finally {
    if (id === requestId) main.removeAttribute('aria-busy')
  }
}

function chips() {
  const objects = selectedObjects(filters.object_ids)
  const active = {
    object_ids: !objects.length ? 'Все публикации' : objects.length > 1
      ? `${objectMatchLabel(filters.object_match)} · ${objects.length}` : objects[0].id === 'utmn' ? '' : objects[0].name,
    q: filters.q,
    topic: cap(filters.topic),
    sentiment: tones[filters.sentiment],
    main_role: { да: 'Главная роль', нет: 'Второстепенная роль', unknown: 'Роль без оценки' }[
      filters.main_role
    ],
    sources:
      filters.sources.length === 1
        ? meta.sources.find((s) => s.id === filters.sources[0])?.name
        : filters.sources.length
          ? 'СМИ · ' + filters.sources.length
          : '',
    excluded: filters.excluded.length ? 'Исключено · ' + filters.excluded.length : '',
  }
  return Object.entries(active)
    .filter(([, label]) => label)
    .map(
      ([field, label]) =>
        `<button data-remove="${field}" class="chip">${esc(label)}${icon('close', 14)}</button>`,
    )
    .join('')
}

function heading(s) {
  $('#heading').innerHTML = `<div class="report-head">
    <div class="report-title"><h1>${esc(filters.title)}</h1>
      <button class="plain square" title="Переименовать отчёт" data-action="rename">${icon('edit', 17)}</button></div>
    <div class="actions">
      <button data-action="dates">${icon('calendar')}${date(filters.date_from)} — ${date(filters.date_to)}${icon('down', 15)}</button>
      <button data-action="filters">${icon('filter')}Фильтры</button>
      <button data-action="save" ${s.total ? '' : 'disabled'}>Сохранить</button>
      <button data-action="export" ${s.total ? '' : 'disabled'}>${icon('download')}Экспорт DOCX</button>
    </div>
    </div><div class="chips">${chips()}</div>`
  $('#tabs').innerHTML = Object.entries(names)
    .map(
      ([key, name]) =>
        `<button data-tab="${key}" ${key === state.tab ? 'aria-current="page"' : ''}>${icon(key)}${name}
    ${key === 'articles' ? `<span class="counter">${amount(s.total)}</span>` : ''}</button>`,
    )
    .join('')
}

function publicationList(full) {
  const { items, summary, page, size } = result
  const pages = Math.ceil(summary.total / size)
  const rows = (full ? items : items.slice(0, 5))
    .map(
      (item) => `
    <tr data-id="${esc(item.id)}">
      <td><button class="title-link" data-article="${esc(item.id)}">${esc(item.title)}</button>
        ${full ? `<p class="lead">${esc(item.lead)}</p>` : ''}</td>
      <td>${source(item.source, item.source_name)}</td>
      <td>${esc(cap(filters.topic || item.topics[0]))}</td>
      <td>${toneBadge(item.sentiment)}</td>
      <td>${date(item.published_at)}</td>
    </tr>`,
    )
    .join('')
  return `<section class="panel publications">
    <div class="section-head">
      <h2>${full ? 'Публикации' : state.order === 'desc' ? 'Последние публикации' : 'Первые публикации'}</h2>
      ${
        full
          ? `<form id="search">${icon('search')}<input type="search" aria-label="Поиск по тексту" name="q" maxlength="300" placeholder="Поиск по тексту" value="${esc(filters.q)}"><button>Найти</button></form>`
          : `<button class="link" data-tab="articles">Все публикации ${icon('arrow', 16)}</button>`
      }
    </div>
    <div class="scroll"><table><thead><tr>
      <th>Заголовок</th><th>Источник</th><th>Тема</th><th>Тональность</th>
      <th><button data-action="order" class="plain">Дата ${icon(state.order === 'desc' ? 'down' : 'up', 15)}</button></th>
    </tr></thead><tbody>${rows}</tbody></table></div>
    ${
      full && pages > 1
        ? `<footer><button data-page="${page - 1}" ${page === 1 ? 'disabled' : ''}>Назад</button>
    <span>${page} из ${pages}</span><button data-page="${page + 1}" ${page === pages ? 'disabled' : ''}>Далее</button></footer>`
        : ''
    }
  </section>`
}

function breakdown(summary) {
  const key = state.tab
  const groups = summary[key]
  const labels = { sources: 'Источник', objects: 'Объект мониторинга', topics: 'Тема', trend: 'Период' }
  const trend = key === 'trend'
  const entries = trend ? buckets(summary.days, filters, state.unit) : groups
  const rows = entries
    .map((g) => {
      const title = trend
        ? date(g.start) + (g.end === g.start ? '' : ' — ' + date(g.end))
        : key === 'sources'
          ? source(g.id, g.name)
          : esc(cap(g.name))
      return `<tr><td><button class="title-link" data-group="${esc(g.id || g.start)}" data-end="${g.end || ''}">${title}</button></td>
      <td><b>${g.total}</b><small>${percent(g.total, summary.total)}</small><div class="meter"><div style="width:${(100 * g.total) / summary.total}%"></div></div></td>
      ${trend ? `<td>${g.sources}</td>` : ''}
      ${key === 'objects' ? `<td>${g.evaluated ? g.main + ' из ' + g.evaluated : 'Без оценки'}</td>` : ''}
      ${Object.keys(tones)
        .map((k) => `<td>${g[k]}</td>`)
        .join('')}</tr>`
    })
    .join('')
  return `<section class="panel breakdown"><div class="section-head"><h2>${trend ? 'По периодам' : names[key]}</h2>
    ${key === 'objects' ? '<button data-action="objects">Добавить объект</button>' : ''}</div>
    <p class="muted">Тональность оценивается для публикации целиком.${key === 'topics' ? ' У публикации может быть несколько тем.' : ''}</p>
    <div class="scroll"><table><thead><tr><th>${labels[key]}</th><th>Публикаций</th>${trend ? '<th>СМИ</th>' : ''}
    ${key === 'objects' ? '<th>Главная роль</th>' : ''}
    ${Object.values(tones)
      .map((t) => `<th>${t}</th>`)
      .join('')}</tr></thead><tbody>${rows}</tbody></table></div>
  </section>`
}

function render() {
  const s = result.summary
  heading(s)
  if (!s.total) {
    main.innerHTML = `<section class="panel empty">${icon('search', 32)}<h2>Публикаций не найдено</h2>
      <p>${meta.first ? 'Измените период или условия поиска.' : 'Ожидаем первую загрузку статей.'}</p>
      <button data-action="filters">Изменить параметры</button>
      ${state.tab === 'objects' ? '<button data-action="objects">Добавить объект</button>' : ''}</section>`
  } else if (state.tab === 'overview') {
    main.innerHTML =
      `<div class="charts">${trendPanel(s, state, false)}${donut(s)}</div>` +
      publicationList(false)
  } else if (state.tab === 'articles') {
    main.innerHTML = publicationList(true)
  } else {
    main.innerHTML = (state.tab === 'trend' ? trendPanel(s, state, true) : '') + breakdown(s)
  }
  drawChart(s, filters, state)
}

async function download(button) {
  button.disabled = true
  try {
    const blob = await api('reports/docx', filters)
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = filters.title + ' ' + filters.date_to + '.docx'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 30000)
  } finally {
    button.disabled = false
  }
}

let creating = false
function parameters(fresh) {
  creating = fresh
  forms.parameters(fresh ? defaults() : filters, meta, fresh)
}

const actions = {
  ...accountActions,
  ...archiveActions,
  save: () => promptSave(filters, result.summary.total),
  new: () => parameters(true),
  filters: () => parameters(false),
  dates: () => forms.dates(filters),
  rename: () => forms.rename(filters),
  close: () => modal.close(),
  export: download,
  objects: () => forms.directory(meta),
  reset: () =>
    forms.parameters({ ...defaults(), title: modal.querySelector('[name=title]').value }, meta, creating),
  chart: () => {
    state.bars = !state.bars
    render()
  },
  order: () => {
    state.order = state.order === 'desc' ? 'asc' : 'desc'
    return refresh()
  },
  all: () => {
    const inputs = [...modal.querySelectorAll('[name=sources]')]
    const checked = inputs.some((i) => !i.checked)
    inputs.forEach((i) => (i.checked = checked))
  },
}

function range(key) {
  const form = modal.querySelector('form')
  const start = new Date(meta.today)
  const lengths = { week: 7, month: 30, year: 365, today: 1 }
  start.setUTCDate(start.getUTCDate() - (lengths[key] || 1) + 1)
  form.date_from.value = key === 'whole' ? meta.first || meta.today : start.toISOString().slice(0, 10)
  form.date_to.value = key === 'whole' ? meta.last || meta.today : meta.today
}

async function click(event) {
  const button = event.target.closest('button,tr[data-id]')
  if (!button || button.disabled) return
  const d = button.dataset
  if (d.action) return actions[d.action](button)
  if (d.range) return range(d.range)
  if (d.tab) {
    state.tab = d.tab
    if (state.page !== 1) await refresh()
    else render()
    window.scrollTo(0, 0)
  }
  if (d.page) {
    await refresh(filters, Number(d.page))
    window.scrollTo(0, 0)
  }
  if (d.tone) return refresh({ ...filters, sentiment: d.tone }, 1, 'articles')
  if (d.remove) {
    const next = { ...filters, [d.remove]: defaults()[d.remove] }
    if (d.remove === 'object_ids') {
      next.object_match = 'any'
      next.main_role = null
      if (filters.title === defaultTitle(filters.object_ids)) next.title = defaultTitle(next.object_ids)
    }
    if (d.remove === 'q') Object.assign(next, { match: 'any', title_only: false })
    return refresh(next)
  }
  if (d.group) {
    const next = { ...filters }
    if (state.tab === 'trend') Object.assign(next, { date_from: d.group, date_to: d.end })
    if (state.tab === 'topics') next.topic = d.group
    if (state.tab === 'sources') next.sources = [d.group]
    if (state.tab === 'objects') {
      next.object_ids = [d.group]
      next.object_match = 'any'
      next.main_role = null
      next.title = defaultTitle(next.object_ids)
    }
    return refresh(next, 1, 'articles')
  }
  if (d.object) {
    const obj = meta.objects.find((o) => o.id === d.object)
    await refresh({ ...defaults(), object_ids: [obj.id], title: defaultTitle([obj.id]) }, 1, 'overview')
    modal.close()
  }
  if (d.article || d.id) {
    const item = await api('articles/' + encodeURIComponent(d.article || d.id))
    forms.article(item, selectedObjects(filters.object_ids))
  }
  if (d.exclude) {
    await refresh(
      { ...filters, excluded: [...filters.excluded, d.exclude] },
      Math.min(state.page, Math.max(1, Math.ceil((result.summary.total - 1) / result.size))),
    )
    modal.close()
  }
}

async function submit(form) {
  const values = new FormData(form)
  const fields = Object.fromEntries(values)
  if (form.id === 'save-report') {
    const saved = await api('reports/archive', { ...filters, title: fields.title })
    modal.close()
    notify(`Отчёт сохранён в архиве. Публикаций — ${amount(saved.total)}`)
    return
  }
  if (form.id === 'change-password' || form.id === 'user-editor') return saveUser(form, fields)
  if (form.id === 'search') return refresh({ ...filters, q: fields.q, match: 'any', title_only: false })
  if (form.id === 'add') {
    fields.variants = fields.variants
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    await api('objects', fields)
    meta = await api('catalog')
    forms.directory(meta)
    return
  }
  if (form.id === 'rename') {
    if (fields.title.trim().length < 2) return notify('Укажите название отчёта')
    filters.title = fields.title.trim()
    heading(result.summary)
  } else if (form.id === 'params') {
    const sources = values.getAll('sources')
    if (meta.sources.length && !sources.length) return notify('Выберите хотя бы одно СМИ')
    fields.sources = sources.length === meta.sources.length ? [] : sources
    fields.title_only = values.has('title_only')
    fields.object_ids = values.getAll('object_ids')
    fields.object_match = values.get('object_match') || 'any'
    for (const key of ['sentiment', 'main_role', 'topic']) fields[key] = fields[key] || null
    if (fields.title === defaultTitle(creating ? ['utmn'] : filters.object_ids))
      fields.title = defaultTitle(fields.object_ids)
    fields.excluded = creating ? [] : filters.excluded
    await refresh(fields, 1, creating ? 'overview' : state.tab)
  } else await refresh({ ...filters, ...fields })
  modal.close()
}

document.addEventListener('change', (event) => {
  const target = event.target
  if (target.id === 'archive-author') {
    const previous = [...target.options].find((o) => o.defaultSelected)?.value || ''
    listReports(1, target.value).catch((err) => {
      target.value = previous
      notify(err.message)
    })
    return
  }
  if (target.name === 'object_ids') {
    const count = target.form.querySelectorAll('[name=object_ids]:checked').length
    target.form.querySelector('.object-match').disabled = count < 2
    const role = target.form.elements.main_role
    role.disabled = count === 0
    if (role.disabled) role.value = ''
  }
  if (target.id === 'unit' || target.id === 'metric') {
    state[target.id] = target.value
    render()
  }
})
document.addEventListener('click', (e) => click(e).catch((err) => notify(err.message)))
document.addEventListener('submit', async (e) => {
  e.preventDefault()
  const button = e.submitter
  if (button) button.disabled = true
  try {
    await submit(e.target)
  } catch (err) {
    notify(err.message)
  } finally {
    if (button) button.disabled = false
  }
})
async function init() {
  await initProfile()
  meta = await api('catalog')
  filters = defaults()
  resizePeriod()
  await refresh()
}
init().catch(
  () =>
    (main.innerHTML =
      '<section class="panel empty">Не удалось загрузить данные. <a href="/">Повторить</a></section>'),
)
