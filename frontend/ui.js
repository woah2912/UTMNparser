export const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch],
  )

export const cap = (value) => (value ? value[0].toUpperCase() + value.slice(1) : '')
export const objectMatchLabel = (mode) =>
  mode === 'all' ? 'все выбранные вместе' : 'хотя бы один из выбранных'
export const date = (iso) => new Date(iso).toLocaleDateString('ru-RU', { timeZone: 'Asia/Yekaterinburg' })
export const tones = {
  positive: 'Позитивная',
  neutral: 'Нейтральная',
  negative: 'Негативная',
  unknown: 'Без оценки',
}
export const roles = {
  university: 'Университет',
  organization: 'Организация',
  person: 'Персона',
  department: 'Подразделение',
  project: 'Проект',
}
export const names = {
  overview: 'Обзор',
  articles: 'Публикации',
  trend: 'Динамика',
  objects: 'Объекты',
  topics: 'Тематика',
  sources: 'СМИ',
}
export const amount = (n) => n.toLocaleString('ru-RU')
export const percent = (n, total) =>
  (total ? n / total : 0).toLocaleString('ru-RU', { style: 'percent', maximumFractionDigits: 1 })
export const option = (value, label, active) =>
  `<option value="${esc(value)}" ${value === active ? 'selected' : ''}>${esc(label)}</option>`
export const toneBadge = (key) => `<span class="badge ${key}"><i></i>${tones[key]}</span>`

const paths = {
  lock: 'M6 10h12a2 2 0 0 1 2 2v8H4v-8a2 2 0 0 1 2-2 M8 10V7a4 4 0 1 1 8 0v3 M12 14v2',
  logout: 'M10 4H4v16h6 M10 12h11m-5-5 5 5-5 5',
  eye: 'M2 12Q12 -3 22 12Q12 27 2 12 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  eyeOff: 'M3 3l18 18 M5 7q-2 2-3 5 6 9 14 6M9 5q8-2 13 7l-3 4',
  overview: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  articles: 'M5 3h15v16a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8h2m1-5v16a2 2 0 0 1-2 2 M10 7h6m-6 5h6m-6 4h4',
  trend: 'M3 3v17h18M6 14l5-6 4 3 6-7',
  objects:
    'M15 20v-1a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v1 M12 7.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0 M16 4a3.5 3.5 0 0 1 0 7m1 3a5 5 0 0 1 5 5v1',
  topics: 'M3 4v7l10 10 8-8L11 3H4a1 1 0 0 0-1 1 M8 8h.01',
  sources: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M3 12h18 M12 3c-5 5-5 13 0 18 5-5 5-13 0-18',
  plus: 'M5 12h14M12 5v14',
  close: 'M6 6l12 12M6 18 18 6',
  calendar: 'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M7 3v4m10-4v4M3 10h18',
  download: 'M12 3v12m-5-5 5 5 5-5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4',
  filter: 'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  edit: 'M4 16 16 4a2.8 2.8 0 0 1 4 4L8 20l-5 1z M14 6l4 4',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  up: 'M6 14l6-6 6 6',
  down: 'M6 10l6 6 6-6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
  external: 'M14 4h6v6M20 4 10 14M10 5H5v14h14v-5',
  bars: 'M4 20v-7m8 7V4m8 16V9',
}
export function icon(name, size = 18) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`
}

const signs = {
  tumentoday: 'ТО',
  '72ru': '72',
  tl: 'ТЛ',
  vsluh: 'В',
  ria: 'РИА',
  rg: 'РГ',
  tyumen_one: 'Т1',
  kp_tumen: 'КП',
  region_tyumen: 'РТ',
}
export function source(id, name) {
  return `<span class="source"><b class="sign" data-source="${esc(id)}">${esc(signs[id] || name[0])}</b>${esc(name)}</span>`
}
