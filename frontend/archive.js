import { api } from './api.js'
import { modal, show } from './forms.js'
import { amount, date, esc, icon, objectMatchLabel, option, tones } from './ui.js'

const path = 'reports/archive'
const period = (f) => date(f.date_from) + ' — ' + date(f.date_to)
const created = (iso) => new Date(iso).toLocaleString('ru-RU', {
  dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Yekaterinburg',
})
const reportTools = (r) => `<div class="report-tools">
  <a class="button" href="/api/v1/${path}/${r.id}/docx" download>${icon('download', 16)} DOCX</a>
  <button class="remove-report" data-action="removeReport" data-remove-id="${r.id}"
    title="Удалить отчёт" aria-label="Удалить отчёт «${esc(r.title || r.filters.title)}»">
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7" />
    </svg>
  </button></div>`

export function promptSave(filters, total) {
  show('Сохранить в архив', `<form id="save-report">
    <label>Название отчёта<input name="title" value="${esc(filters.title)}" required
      minlength="2" maxlength="160" autofocus></label>
    <p>${period(filters)} · Публикаций — ${amount(total)}</p>
    <small>Сохранятся все страницы выборки и текущие показатели. Отчёт будет доступен вам и администраторам.</small>
    <footer><button type="button" data-action="close">Отмена</button>
    <button class="primary" type="submit">Сохранить в архив</button></footer></form>`)
}

function pages(action, page, more) {
  if (!more && page === 1) return ''
  return `<footer><button data-action="${action}" data-number="${page - 1}" ${page === 1 ? 'disabled' : ''}>Назад</button>
    <span>Стр. ${page}</span><button data-action="${action}" data-number="${page + 1}" ${more ? '' : 'disabled'}>Далее</button></footer>`
}

let archivePage = 1
let authorId = ''
let listRequest = 0
let entries = []
let current

export async function list(page, author = authorId) {
  const request = ++listRequest
  const query = new URLSearchParams({ page })
  if (author) query.set('author_id', author)
  const { items, has_next, authors } = await api(`${path}?${query}`)
  if (request !== listRequest) return
  if (!items.length && page > 1) return list(page - 1, author)
  entries = items
  current = null
  archivePage = page
  authorId = author
  const filter = authors ? `<label class="archive-filter">Сотрудник
    <select id="archive-author"><option value="">Все сотрудники</option>
    ${authors.map((a) => option(String(a.id), a.name + ' · ' + a.username, author)).join('')}
    </select></label>` : ''
  const rows = items.map((r) => `<tr><td>
    <button class="title-link" data-action="viewSaved" data-report="${r.id}">${esc(r.title)}</button>
    <small>${period(r)} · Публикаций — ${amount(r.total)}</small>
    <small>Сохранён ${created(r.created_at)}</small>
    </td>${authors ? `<td class="archive-author">${esc(r.author.name)}<small>${esc(r.author.username)}</small></td>` : ''}
    <td>${reportTools(r)}</td></tr>`).join('')
  const empty = author ? '<p>У выбранного сотрудника пока нет отчётов.</p>' :
    '<h3>В архиве пока нет отчётов</h3><p>Нажмите «Сохранить» в отчёте, чтобы он появился здесь.</p>'
  const table = `<table class="archive-table"><thead><tr><th>Отчёт</th>
    ${authors ? '<th>Автор отчёта</th>' : ''}<th>Действия</th></tr></thead><tbody>${rows}</tbody></table>`
  show('Архив отчётов', `<div class="archive">${filter}${rows ? table : empty}
    </div>${pages('archive', page, has_next)}`, true)
}

async function view(page) {
  const { id, filters: f, summary: s, object_name, source_names, created_at } = current
  const items = await api(`${path}/${id}/articles?page=${page}&size=20`)
  const articles = items.map((a) => {
    const title = /^https?:\/\//i.test(a.url)
      ? `<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.title)} ${icon('external', 13)}</a>`
      : esc(a.title)
    return `<div class="archive-row"><div>${title}<small>${esc(a.source_name)} · ${date(a.published_at)}</small></div></div>`
  }).join('')
  const context = f.q ? [f.q, f.match === 'all' ? 'все фразы' : 'любая фраза',
    f.title_only ? 'только заголовки' : 'весь текст'].join(' · ') : 'Без ограничения'
  const role = f.main_role === 'unknown' ? 'Без оценки' : f.main_role || 'Любая'
  const params = [
    ...(f.object_ids.length > 1 ? [['Отбор по объектам', objectMatchLabel(f.object_match)]] : []),
    ['Контекст', context], ['Главная роль', role], ['Тема', f.topic || 'Все темы'],
    [s.sentiment_scope === 'utmn' ? 'Тональность к ТюмГУ' : 'Тональность публикации', tones[f.sentiment] || 'Любая'], ['СМИ', source_names.join(', ') || 'Все источники'],
    ['Исключено вручную', s.excluded], ['Точных копий', s.copies],
  ]
  const stats = [['Публикации', s.total], ...Object.entries(tones).map(([k, label]) => [label, s[k]])]
  show(f.title, `<div class="archive">
    <div class="archive-tools"><button class="link" data-action="backToArchive">← В архив</button>${reportTools(current)}</div>
    <h3>${esc(object_name)} · ${period(f)}</h3><small>Сохранён ${created(created_at)} · Автор отчёта — ${esc(current.author.name)}</small>
    ${s.sentiment_scope === 'utmn' ? '<p class="muted">В этом отчёте оценивалась тональность по отношению к ТюмГУ.</p>' : ''}
    <div class="archive-stats">${stats.map(([label, count]) =>
      `<div><small>${label}</small><b>${amount(count)}</b></div>`).join('')}</div>
    <details><summary>Параметры отчёта</summary>
      ${params.map(([k, v]) => `<p><b>${k}</b> · ${esc(v)}</p>`).join('')}
    </details>
    <h3 id="saved-items">Публикации отчёта</h3>${articles}
    </div>${pages('savedPage', page, page * 20 < s.total)}`, true)
}

function confirmRemoval(report) {
  const dialog = document.createElement('dialog')
  dialog.setAttribute('aria-labelledby', 'remove-title')
  dialog.innerHTML = `<div class="archive">
    <h2 id="remove-title">Удалить отчёт из архива?</h2>
    <p><b>${esc(report.title)}</b></p>
    <small>${period(report)} · Сохранён ${created(report.created_at)}</small>
    <small>Автор отчёта — ${esc(report.author.name)} (${esc(report.author.username)})</small>
    <p>Восстановить отчёт будет нельзя. Публикации останутся в базе.</p>
    </div><footer><button autofocus>Отмена</button><button class="confirm-remove">Удалить отчёт</button></footer>`
  document.body.append(dialog)
  return new Promise((resolve) => {
    dialog.querySelector('[autofocus]').onclick = () => dialog.close()
    dialog.querySelector('.confirm-remove').onclick = () => dialog.close('delete')
    dialog.onclose = () => {
      dialog.remove()
      resolve(dialog.returnValue === 'delete')
    }
    dialog.showModal()
  })
}

async function removeReport(button) {
  const id = Number(button.dataset.removeId)
  const report = current?.id === id ? { ...current.filters, ...current } : entries.find((r) => r.id === id)
  if (!report || !(await confirmRemoval(report))) return
  button.disabled = true
  try {
    const query = new URLSearchParams({ created_at: report.created_at })
    await api(`${path}/${id}?${query}`, undefined, 'DELETE')
    if (modal.open && button.isConnected) await list(archivePage)
  } finally {
    button.disabled = false
  }
}

export const archiveActions = {
  removeReport,
  archive: (button) => button.dataset.number ? list(Number(button.dataset.number)) : list(1, ''),
  backToArchive: () => list(archivePage),
  viewSaved: async (button) => {
    current = await api(`${path}/${button.dataset.report}`)
    await view(1)
  },
  savedPage: async (button) => {
    await view(Number(button.dataset.number))
    document.querySelector('#saved-items')?.scrollIntoView()
  },
}

