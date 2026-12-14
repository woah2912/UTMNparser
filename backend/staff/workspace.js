const el = id => document.getElementById(id);
const views = {publications: 'Публикации', objects: 'Объекты', reports: 'Отчёт'};
const roles = {
  university: 'Университет', organization: 'Организация или подразделение',
  person: 'Персона', project: 'Проект', other: 'Другое',
};
const tones = {positive: 'Позитивная', neutral: 'Нейтральная', negative: 'Негативная'};
const reviews = {
  confirmed: 'Оценка сотрудника',
  needs_review: 'Требует проверки', pending: 'Ожидает анализа',
};
const localDate = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Yekaterinburg',
});

let options = {objects: [], sources: [], can_edit: false};
let view = 'publications';
let filters = {};
let page = 1;
let total = 0;
let resultRequest = 0;
let detailRequest = 0;
let currentArticle = null;
let editingObject = null;
let exporting = false;
let savingReview = false;
let savingObject = false;
const excluded = new Set();

function readableText(value) {
  return (value ?? '').replace(/&(?:amp;)*(?:nbsp(?:;|\b)|#0*160;|#x0*a0;)|\u00a0/gi, ' ');
}

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (className) element.className = className;
  return element;
}

function button(name, className, action) {
  const control = node('button', name, className);
  control.type = 'button';
  control.addEventListener('click', action);
  return control;
}

async function request(path, data, method = 'POST') {
  const response = await fetch(path, data === undefined ? undefined : {
    method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || 'Запрос не выполнен. Попробуйте ещё раз.');
  }
  return response;
}

async function json(path, data, method) {
  return (await request(path, data, method)).json();
}

function message(element, value = '') {
  element.textContent = value;
  element.hidden = !value;
}

function sourceIds() {
  return Array.from(el('source-options').querySelectorAll('input:checked'), input => input.value);
}

function updateSourceSummary() {
  const count = sourceIds().length;
  el('source-summary').textContent = count ? `Выбрано: ${count}` : 'Все источники';
}

function renderOptions() {
  const selectedObject = el('object-filter').value;
  const select = el('object-filter');
  select.replaceChildren(new Option('Все публикации', ''));
  options.objects.forEach(object => select.add(new Option(object.name, object.id)));
  select.value = options.objects.some(object => object.id === selectedObject) ? selectedObject : '';

  const selectedSources = new Set(sourceIds());
  const list = el('source-options');
  list.replaceChildren();
  for (const source of options.sources) {
    const input = node('input');
    input.type = 'checkbox';
    input.value = source.source;
    input.checked = selectedSources.has(source.source);
    const label = node('label', undefined, 'checkbox');
    label.append(input, node('span', source.source_name));
    list.append(label);
  }
  if (!options.sources.length) list.append(node('p', 'Источников с публикациями пока нет.', 'meta'));
  updateSourceSummary();
}

function readFilters() {
  return {
    object_id: el('object-filter').value,
    q: el('query').value.trim(),
    sources: sourceIds(),
    sentiment: el('tone-filter').value,
    review: el('review-filter').value,
    date_from: el('date-from').value || null,
    date_to: el('date-to').value || null,
  };
}

function reportSelection() {
  return {filters, excluded: [...excluded]};
}

function classifiedTone(record) {
  return record.sentiment || record.sentiment_prediction?.sentiment;
}

function topicsFor(record) {
  if (record.topic?.length) return {labels: record.topic, kind: 'Темы'};
  if (record.topic_primary) return {labels: [record.topic_primary], kind: 'Основная тема'};
  if (record.topic_candidates?.length) {
    return {labels: record.topic_candidates, kind: 'По ключевым словам'};
  }
  return {labels: [], kind: ''};
}

function renderPublications(records) {
  const list = el('article-rows');
  list.replaceChildren();
  const objectId = filters.object_id || '';
  for (const a of records) {
    const row = node('tr');
    const first = node('td');
    const title = readableText(a.title);
    first.append(button(title, 'article-title', () => openArticle(a.id, objectId)),
      node('p', `${a.source_name} · ${localDate.format(new Date(a.published_at))}`, 'meta article-meta'));
    const theme = node('td');
    const topics = topicsFor(a);
    theme.textContent = topics.labels[0] || 'Ожидает анализа';
    const tone = node('td');
    const value = classifiedTone(a);
    const status = reviews[a.review_state];
    tone.append(node('span', tones[value] || 'Без оценки', `badge ${value || 'pending'}`));
    if (status && (a.review_state === 'needs_review' || view === 'reports')) {
      tone.append(node('small', status, 'meta profile-meta'));
    }
    row.append(first, theme, tone);
    if (view === 'reports') {
      const actions = node('td');
      const remove = button('Исключить', 'plain', () => {
        excluded.add(a.id);
        void loadResults();
      });
      remove.setAttribute('aria-label', `Исключить из отчёта: ${title}`);
      actions.append(remove);
      row.append(actions);
    }
    list.append(row);
  }
}

function renderObjects() {
  const list = el('object-list');
  list.replaceChildren();
  el('object-count').textContent = options.objects.length;
  el('add-object').hidden = !options.can_edit;
  for (const object of options.objects) {
    const entry = node('li');
    const content = node('div', undefined, 'object-record');
    content.append(node('strong', object.name), node('p', roles[object.role] || object.role, 'meta'));
    if (object.variants.length) {
      const variants = node('div', undefined, 'object-variants');
      object.variants.forEach(variant => variants.append(node('span', variant)));
      content.append(variants);
    }
    const actions = node('div', undefined, 'object-actions');
    actions.append(button('Публикации', 'secondary', () => {
      clearFilters();
      el('object-filter').value = object.id;
      syncObjectFilters();
      filters = readFilters();
      if (view === 'publications') void loadResults();
      else location.hash = 'publications';
    }));
    if (object.id !== 'utmn' && options.can_edit) {
      actions.append(button('Изменить', 'plain', () => showObjectForm(object)));
    }
    entry.append(content, actions);
    list.append(entry);
  }
  if (!options.objects.length) list.append(node('li', 'Объектов пока нет.'));
}

async function loadResults() {
  if (view === 'objects') return;
  const token = ++resultRequest;
  const report = view === 'reports';
  el('export').disabled = true;
  el('previous').disabled = true;
  el('next').disabled = true;
  el('result-count').textContent = 'Загрузка…';
  el('excluded-info').hidden = !excluded.size;
  el('excluded-count').textContent = `Исключено вручную: ${excluded.size}`;
  el('article-rows').replaceChildren();
  el('empty').hidden = true;
  message(el('notice'));
  try {
    const path = report ? '/api/staff/report/preview' : '/api/staff/publications';
    const result = await json(`${path}?page=${page}`, report ? reportSelection() : filters);
    if (token !== resultRequest) return;
    total = result.total;
    const last = Math.max(1, Math.ceil(total / result.page_size));
    if (page > last) {
      page = last;
      await loadResults();
      return;
    }
    el('result-count').textContent = report && total !== result.matched
      ? `${total} из ${result.matched}` : total.toLocaleString('ru-RU');
    el('empty').hidden = Boolean(total);
    el('articles').hidden = !total;
    el('export').disabled = !total || exporting;
    el('pagination').hidden = last < 2;
    el('page-number').textContent = `${page} / ${last}`;
    el('previous').disabled = page <= 1;
    el('next').disabled = page >= last;
    renderPublications(result.items);
  } catch (error) {
    if (token !== resultRequest) return;
    total = 0;
    el('result-count').textContent = 'Выборка недоступна';
    el('articles').hidden = true;
    el('pagination').hidden = true;
    message(el('notice'), error.message);
  }
}

function openView() {
  const target = location.hash.slice(1);
  view = Object.hasOwn(views, target) ? target : 'publications';
  resultRequest++;
  page = 1;
  el('page-title').textContent = views[view];
  for (const link of document.querySelectorAll('nav [data-view]')) {
    if (link.dataset.view === view) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  const report = view === 'reports';
  el('report-controls').hidden = !report;
  el('exclude-header').hidden = !report;
  el('objects').hidden = view !== 'objects';
  el('publications').hidden = view === 'objects';
  el('make-report').hidden = view !== 'publications';
  el('add-object').hidden = true;
  el('submit-filters').textContent = report ? 'Сформировать отчёт' : 'Применить';
  el('results-title').textContent = report ? 'Публикации в отчёте' : 'Найденные публикации';
  message(el('notice'));
  if (view === 'objects') renderObjects();
  else void loadResults();
}

function clearFilters() {
  el('filters').reset();
  el('object-filter').value = '';
  el('source-options').querySelectorAll('input').forEach(input => {input.checked = false;});
  updateSourceSummary();
  syncObjectFilters();
  filters = readFilters();
  excluded.clear();
  page = 1;
}

function syncObjectFilters() {
  const custom = !['', 'utmn'].includes(el('object-filter').value);
  if (custom) {
    el('tone-filter').value = '';
    el('review-filter').value = '';
  }
  el('tone-filter').disabled = custom;
  el('review-filter').disabled = custom;
}

function fillArticleReview(a) {
  const forecast = a.sentiment_prediction;
  const label = tones[classifiedTone(a)] || 'Без оценки';
  const status = reviews[a.review_state];
  el('article-tone').textContent = status ? `${label} · ${status}` : label;
  message(el('article-evidence'), readableText(forecast?.evidence));
  message(el('article-reason'), forecast?.review_reason);
  el('article-review').hidden = !a.can_review;
  el('manual-tone').value = a.sentiment || '';
  el('confirm-tone').hidden = !forecast?.sentiment || forecast.sentiment === a.sentiment;
}

async function openArticle(id, objectId) {
  const token = ++detailRequest;
  try {
    const a = await json(`/api/articles/${encodeURIComponent(id)}?object_id=${encodeURIComponent(objectId)}`);
    if (token !== detailRequest) return;
    currentArticle = a;
    const objectName = options.objects.find(object => object.id === objectId)?.name || 'ТюмГУ';
    el('article-title').textContent = readableText(a.title);
    el('article-meta').textContent = `${a.source_name} · ${localDate.format(new Date(a.published_at))}`;
    el('assessment-title').textContent = `Тональность · ${objectName}`;
    el('article-text').textContent = readableText(a.text);
    const topics = topicsFor(a);
    el('article-topics').textContent = topics.labels.length
      ? `${topics.kind}: ${topics.labels.join(', ')}` : 'Тема ожидает анализа';
    const url = new URL(a.url);
    const link = el('article-url');
    link.hidden = !['http:', 'https:'].includes(url.protocol);
    if (!link.hidden) link.href = url.href;
    fillArticleReview(a);
    message(el('article-feedback'));
    if (!el('article-dialog').open) el('article-dialog').showModal();
  } catch (error) {
    if (token === detailRequest) message(el('notice'), error.message);
  }
}

async function saveTone(sentiment) {
  const a = currentArticle;
  if (!a?.can_review || !sentiment || savingReview) return;
  savingReview = true;
  const controls = el('article-review').querySelectorAll('button, select');
  controls.forEach(control => {control.disabled = true;});
  message(el('article-feedback'), 'Сохранение…');
  try {
    const result = await json(`/api/articles/${encodeURIComponent(a.id)}/sentiment`, {
      sentiment, revision: a.revision, previous_sentiment: a.sentiment,
    }, 'PUT');
    if (currentArticle === a) {
      Object.assign(a, result);
      fillArticleReview(a);
      message(el('article-feedback'), 'Оценка сохранена.');
    }
    void loadResults();
  } catch (error) {
    if (currentArticle === a) message(el('article-feedback'), error.message);
  } finally {
    savingReview = false;
    controls.forEach(control => {control.disabled = false;});
  }
}

function showObjectForm(object = null) {
  if (!options.can_edit || savingObject) return;
  editingObject = object;
  el('object-title').textContent = object ? 'Изменить объект' : 'Добавить объект';
  el('object-name').value = object?.name || '';
  el('object-role').value = object?.role || 'organization';
  el('object-variants').value = object?.variants.join('\n') || '';
  message(el('object-error'));
  el('object-dialog').showModal();
}

async function saveObject(event) {
  event.preventDefault();
  if (savingObject) return;
  const editing = editingObject;
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  const details = {
    name: el('object-name').value.trim(), role: el('object-role').value,
    variants: el('object-variants').value.split(/\r?\n/).map(line => line.trim()).filter(Boolean),
  };
  if (details.name.length < 2 || details.variants.length > 30 ||
      details.variants.some(variant => variant.length < 2 || variant.length > 160)) {
    message(el('object-error'), 'Название и каждый вариант должны содержать от 2 до 160 символов. Можно сохранить до 30 вариантов.');
    return;
  }
  message(el('object-error'));
  savingObject = true;
  submit.disabled = true;
  try {
    const path = '/api/staff/objects' + (editing ? '/' + encodeURIComponent(editing.id) : '');
    const saved = await json(path, details, editing ? 'PUT' : 'POST');
    options.objects = [...options.objects.filter(object => object.id !== saved.id), saved]
      .sort((a, b) => Number(b.id === 'utmn') - Number(a.id === 'utmn') || a.name.localeCompare(b.name, 'ru'));
    renderOptions();
    if (view === 'objects') renderObjects();
    el('object-dialog').close();
  } catch (error) {
    message(el('object-error'), error.message);
  } finally {
    savingObject = false;
    submit.disabled = false;
  }
}

async function exportReport() {
  if (exporting || !total || view !== 'reports') return;
  exporting = true;
  el('export').disabled = true;
  message(el('notice'));
  try {
    const response = await request('/api/staff/report', reportSelection());
    const file = URL.createObjectURL(await response.blob());
    const link = node('a');
    link.href = file;
    link.download = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') || '')?.[1] ||
      'utmn-media-report.docx';
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(file), 1000);
  } catch (error) {
    message(el('notice'), error.message);
  } finally {
    exporting = false;
    if (view === 'reports') el('export').disabled = !total;
  }
}

el('filters').addEventListener('submit', event => {
  event.preventDefault();
  filters = readFilters();
  excluded.clear();
  page = 1;
  el('source-picker').open = false;
  void loadResults();
});
el('reset-filters').addEventListener('click', () => {clearFilters(); void loadResults();});
el('object-filter').addEventListener('change', syncObjectFilters);
el('source-options').addEventListener('change', updateSourceSummary);
document.addEventListener('click', event => {
  if (!el('source-picker').contains(event.target)) el('source-picker').open = false;
});
el('previous').addEventListener('click', () => {page--; void loadResults();});
el('next').addEventListener('click', () => {page++; void loadResults();});
el('restore').addEventListener('click', () => {excluded.clear(); page = 1; void loadResults();});
el('export').addEventListener('click', exportReport);
el('add-object').addEventListener('click', () => showObjectForm());
el('cancel-object').addEventListener('click', () => el('object-dialog').close());
el('object-form').addEventListener('submit', saveObject);
el('article-review').addEventListener('submit', event => {
  event.preventDefault();
  void saveTone(el('manual-tone').value);
});
el('confirm-tone').addEventListener('click', () => void saveTone(currentArticle?.sentiment_prediction?.sentiment));
el('article-dialog').addEventListener('close', () => {currentArticle = null; detailRequest++;});
window.addEventListener('hashchange', openView);

json('/api/staff/options').then(result => {
  options = result;
  renderOptions();
  filters = readFilters();
  openView();
}).catch(error => {
  el('result-count').textContent = 'Выборка недоступна';
  message(el('notice'), error.message);
});
