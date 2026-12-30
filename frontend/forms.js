import { cap, date, esc, icon, objectMatchLabel, option, roles, source, toneBadge, tones } from './ui.js'

export const modal = document.querySelector('#modal')

export function show(title, content, wide = false) {
  modal.className = wide ? 'wide' : ''
  modal.innerHTML = `<div class="dialog-head"><h2 id="modal-title">${esc(title)}</h2>
    <button class="plain square" data-action="close" aria-label="Закрыть">${icon('close', 22)}</button></div>${content}`
  if (!modal.open) modal.showModal()
  modal.scrollTop = 0
}

const titleField = (value) =>
  `<label>Название отчёта<input required minlength="2" maxlength="160" name="title" value="${esc(value)}"></label>`
const controls = (
  submit,
  extra = '',
) => `<footer>${extra}<button type="button" data-action="close">Отмена</button>
  <button class="primary" type="submit">${submit}</button></footer>`
const presets = [
  ['today', 'Сегодня'],
  ['week', '7 дней'],
  ['month', '30 дней'],
  ['year', 'Год'],
  ['whole', 'Весь период'],
]

function period(f) {
  return `<div class="pair">
    <label>С<input type="date" name="date_from" required min="1900-01-01" max="2100-12-31" value="${f.date_from}"></label>
    <label>По<input type="date" name="date_to" required min="1900-01-01" max="2100-12-31" value="${f.date_to}"></label>
  </div><div class="presets">${presets.map(([v, n]) => `<button type="button" data-range="${v}">${n}</button>`).join('')}</div>`
}

export function dates(f) {
  show('Период публикации', `<form id="dates">${period(f)}${controls('Применить')}</form>`)
}

export function rename(f) {
  show('Название отчёта', `<form id="rename">${titleField(f.title)}${controls('Сохранить')}</form>`)
  modal.querySelector('input').select()
}

export function parameters(f, meta, fresh) {
  const sources = meta.sources.map(
    (s) => `<label class="check">
    <input type="checkbox" name="sources" value="${esc(s.id)}" ${!f.sources.length || f.sources.includes(s.id) ? 'checked' : ''}>${esc(s.name)}</label>`,
  )
  show(
    fresh ? 'Новый отчёт' : 'Параметры отчёта',
    `<form id="params">
    ${titleField(f.title)}
    <fieldset class="object-filter">
      <legend>Объекты мониторинга</legend>
      <small>Снимите все отметки, чтобы показать все публикации.</small>
      <div class="object-options">${meta.objects.map((o) =>
        `<label class="check"><input type="checkbox" name="object_ids" value="${esc(o.id)}"
          ${f.object_ids.includes(o.id) ? 'checked' : ''}>${esc(o.name)}</label>`).join('')}</div>
      <fieldset class="object-match" aria-label="Условие отбора по объектам" ${f.object_ids.length < 2 ? 'disabled' : ''}>
        <label class="check"><input type="radio" name="object_match" value="any"
          ${f.object_match !== 'all' ? 'checked' : ''}>${objectMatchLabel('any')}</label>
        <label class="check"><input type="radio" name="object_match" value="all"
          ${f.object_match === 'all' ? 'checked' : ''}>${objectMatchLabel('all')}</label>
      </fieldset>
    </fieldset>
    <div class="pair">
      <label>Главная роль<select name="main_role" ${f.object_ids.length ? '' : 'disabled'}><option value="">Любая</option>
        ${option('да', 'Да', f.main_role)}${option('нет', 'Нет', f.main_role)}${option('unknown', 'Без оценки', f.main_role)}</select></label>
      <label>Тональность публикации<select name="sentiment"><option value="">Любая</option>${Object.entries(tones)
        .map(([v, n]) => option(v, n, f.sentiment)).join('')}</select></label>
    </div>
    <div class="context"><label>Контекст<input name="q" maxlength="300" placeholder="Слова или фразы через запятую" value="${esc(f.q)}"></label>
      <select aria-label="Условие поиска" name="match">${option('any', 'Любая фраза', f.match)}${option('all', 'Все фразы', f.match)}</select>
    </div>
    <label class="check"><input type="checkbox" name="title_only" ${f.title_only ? 'checked' : ''}>Только в заголовках</label>
    <label>Тема<select name="topic"><option value="">Все темы</option>${meta.topics.map((t) => option(t, cap(t), f.topic)).join('')}</select></label>
    <fieldset><legend>Период публикации</legend>${period(f)}</fieldset>
    <fieldset><legend>СМИ</legend>
      <button type="button" class="link all" data-action="all">Выбрать все / снять выбор</button>
      <div class="checks">${sources.join('')}</div>
    </fieldset>
    ${controls(fresh ? 'Создать отчёт' : 'Применить', '<button class="link reset" type="button" data-action="reset">Сбросить фильтры</button>')}
  </form>`,
    true,
  )
}

export function directory(meta) {
  show(
    'Объекты мониторинга',
    `<div class="directory">
    ${meta.objects
      .map(
        (obj) => `<div><div><h3>${esc(obj.name)}</h3>
      <small>${esc(roles[obj.role] || obj.role)} · Публикаций за всё время — ${obj.count}</small>
      <p>${obj.variants.map(esc).join(', ')}</p></div>
      <button data-object="${esc(obj.id)}">В отчёт ${icon('arrow', 15)}</button></div>`,
      )
      .join('')}
    </div><form id="add"><h3>Добавить объект</h3>
      <div class="pair"><label>Название<input name="name" required minlength="2" maxlength="160"></label>
      <label>Тип<select name="role">${Object.entries(roles)
        .slice(1)
        .map(([v, n]) => option(v, n))
        .join('')}</select></label></div>
      <label>Варианты названия<input name="variants" placeholder="Сокращения и формы слова через запятую"></label>
      <small>В базе ищем сразу, на сайтах СМИ — со следующего сбора. Укажите нужные падежные формы. Регистр не важен.</small>
      ${controls('Добавить объект')}</form>`,
    true,
  )
}

export function article(item, objects) {
  const url = /^https?:\/\//i.test(item.url) ? esc(item.url) : ''
  const texts = [item.subtitle, item.lead].filter(
    (s, i, a) => s && a.indexOf(s) === i && s !== item.title && !item.text.includes(s),
  )
  const roles = { да: 'Главная роль', нет: 'Второстепенная роль' }
  const mentions = new Map(item.mentions.map((m) => [m.name, m.object_main_role]))
  show(
    'Публикация',
    `<article>
    <div class="article-info">${source(item.source, item.source_name)}<time>${date(item.published_at)}</time></div>
    <h1>${esc(item.title)}</h1>
    <div class="article-info">Тональность публикации ${toneBadge(item.sentiment)}</div>
    ${objects.filter((o) => mentions.has(o.name)).map((o) =>
      `<p class="muted">${esc(o.name)} · ${roles[mentions.get(o.name)] || 'Роль без оценки'}</p>`).join('')}
    <p class="muted">${item.topics.map((t) => esc(cap(t))).join(' · ')}</p>
    ${texts.map((t) => `<p><b>${esc(t)}</b></p>`).join('')}
    <div class="body-text">${esc(item.text)}</div>
    </article>
    <footer><button data-exclude="${esc(item.id)}">Исключить из отчёта</button>
    ${url ? `<a class="button primary" href="${url}" rel="noopener noreferrer" target="_blank">Открыть в СМИ ${icon('external', 16)}</a>` : ''}</footer>`,
    true,
  )
}
