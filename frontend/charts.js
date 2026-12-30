import { amount, date, icon, option, percent, tones } from './ui.js'

const palette = { positive: '#16ae87', neutral: '#447af1', negative: '#f2636c', unknown: '#b9c5d6' }
const day = 86400000
const iso = (value) => new Date(value).toISOString().slice(0, 10)
const month = (value, full = false) =>
  new Date(value)
    .toLocaleDateString('ru-RU', { month: 'short', year: full ? 'numeric' : undefined, timeZone: 'UTC' })
    .replace(' г.', '')
    .replace('.', '')

export function donut(data) {
  let offset = 0
  const keys = Object.keys(tones).filter((k) => k !== 'unknown' || data.unknown)
  const arcs = keys
    .map((key) => {
      const length = (100 * data[key]) / data.total
      const gap = length === 100 ? 0 : Math.min(0.38, length * 0.2)
      const arc = `<circle cx="100" cy="100" r="85" fill="none" stroke="${palette[key]}" stroke-width="21"
      pathLength="100" stroke-dasharray="${length - gap} 100" stroke-dashoffset="${-offset}" />`
      offset += length
      return arc
    })
    .join('')
  return `<section class="panel donut">
    <h2>Тональность публикаций</h2>
    <div class="distribution">
      <div class="ring">
        <svg viewBox="0 0 200 200" aria-hidden="true"><g transform="rotate(-90 100 100)">${arcs}</g></svg>
        <div><strong>${amount(data.total)}</strong>Всего</div>
      </div>
      <div class="legend">${keys
        .map(
          (key) => `<button data-tone="${key}">
        <i style="background:${palette[key]}"></i>${tones[key]}<b>${amount(data[key])}</b>
        <span>${percent(data[key], data.total)}</span></button>`,
        )
        .join('')}</div>
    </div>
  </section>`
}

export function buckets(days, filters, unit) {
  const first = Date.parse(filters.date_from)
  const end = Date.parse(filters.date_to)
  const map = new Map(days.map((d) => [d.day, d]))
  const values = []
  for (let time = first; time <= end; time += day) {
    const key = iso(time)
    const previous = values.at(-1)
    if (
      !previous ||
      unit === 'day' ||
      (unit === 'week' && previous.length === 7) ||
      (unit === 'month' && previous.start.slice(0, 7) !== key.slice(0, 7))
    ) {
      values.push({
        start: key,
        length: 0,
        total: 0,
        positive: 0,
        negative: 0,
        neutral: 0,
        unknown: 0,
        sources: new Set(),
      })
    }
    const group = values.at(-1)
    group.end = key
    group.length++
    const data = map.get(key)
    if (data) {
      for (const field of ['total', ...Object.keys(tones)]) group[field] += data[field]
      data.sources.forEach((id) => group.sources.add(id))
    }
  }
  return values.map((group) => ({ ...group, sources: group.sources.size }))
}

export function trendPanel(summary, state, full) {
  const { unit, metric, bars } = state
  const types = { total: 'Публикации', sentiment: 'Тональность публикаций', sources: 'Источники' }
  const periods = { day: 'По дням', week: 'По неделям', month: 'По месяцам' }
  return `<section class="panel trend ${full ? 'expanded' : ''}">
    <div class="section-head">
      <h2>Динамика упоминаний</h2>
      <div class="actions">
        ${
          full
            ? `<select aria-label="Показатель" id="metric">${Object.entries(types)
                .map(([v, n]) => option(v, n, metric))
                .join('')}</select>`
            : ''
        }
        <select aria-label="Шаг графика" id="unit">${Object.entries(periods)
          .map(([v, n]) => option(v, n, unit))
          .join('')}</select>
        ${full ? `<button class="square" data-action="chart" title="Сменить вид графика">${icon(bars ? 'trend' : 'bars')}</button>` : ''}
      </div>
    </div>
    <div class="chart"><canvas tabindex="0" aria-label="График по периодам. Используйте стрелки для просмотра значений."></canvas><div class="tooltip" hidden></div></div>
    ${
      full && metric === 'sentiment'
        ? `<div class="keys">${Object.keys(tones)
            .filter((k) => summary[k])
            .map((k) => `<span><i style="background:${palette[k]}"></i>${tones[k]}</span>`)
            .join('')}</div>`
        : ''
    }
  </section>`
}

let observer
export function drawChart(summary, filters, state) {
  observer?.disconnect()
  const canvas = document.querySelector('canvas')
  if (!canvas) return
  const data = buckets(summary.days, filters, state.unit)
  const tooltip = canvas.nextElementSibling
  const full = state.tab === 'trend'
  const metric = full ? state.metric : 'total'
  const keys = metric === 'sentiment' ? Object.keys(tones).filter((k) => summary[k]) : [metric]
  const top = Math.max(1, ...data.map((d) => Math.max(...keys.map((k) => d[k]))))
  const step = Math.max(1, Math.ceil(top / 5))
  const max = step * (top < 5 ? top : 5)
  let focus = -1
  let x, spacing
  function paint() {
    const w = canvas.clientWidth,
      h = canvas.clientHeight,
      ratio = window.devicePixelRatio || 1
    canvas.width = w * ratio
    canvas.height = h * ratio
    const ctx = canvas.getContext('2d')
    ctx.scale(ratio, ratio)
    const baseline = h - 30,
      left = 32,
      right = w - 23
    const bars = state.bars && full
    const y = (n) => baseline - ((baseline - 12) * n) / max
    spacing = (right - left) / Math.max(1, data.length - (bars ? 0 : 1))
    x = (i) => (data.length === 1 ? (right + left) / 2 : left + spacing * (i + (bars ? 0.5 : 0)))
    ctx.font = '12px "Segoe UI", sans-serif'
    ctx.fillStyle = '#74839b'
    ctx.lineWidth = 1
    ctx.strokeStyle = '#e3e9f2'
    ctx.textAlign = 'right'
    for (let n = 0; n <= max; n += step) {
      ctx.setLineDash(n ? [4, 4] : [])
      ctx.beginPath()
      ctx.moveTo(left, y(n))
      ctx.lineTo(right, y(n))
      ctx.stroke()
      ctx.fillText(n, left - 12, y(n) + 4)
    }
    ctx.setLineDash([])
    ctx.textAlign = 'center'
    const slots = Math.min(data.length, Math.max(2, Math.floor(w / 86)))
    for (let i = 0; i < slots; i++) {
      const index = Math.round((i * (data.length - 1)) / Math.max(1, slots - 1))
      const crossesYear = filters.date_from.slice(0, 4) !== filters.date_to.slice(0, 4)
      const label =
        state.unit === 'month'
          ? month(data[index].start, crossesYear)
          : date(data[index].start).slice(0, 5) + (crossesYear ? '.' + data[index].start.slice(2, 4) : '')
      ctx.fillText(label, Math.min(w - ctx.measureText(label).width / 2, x(index)), h - 4)
    }
    keys.forEach((key, idx) => {
      const color = palette[key] || '#2866ed'
      ctx.strokeStyle = color
      ctx.fillStyle = color
      if (bars) {
        const width = Math.min(46, spacing * 0.78) / keys.length
        data.forEach((d, i) =>
          ctx.fillRect(
            x(i) + width * (idx - keys.length / 2),
            y(d[key]),
            Math.max(0.7, width - 1),
            baseline - y(d[key]),
          ),
        )
        return
      }
      ctx.beginPath()
      ctx.moveTo(x(0), y(data[0][key]))
      for (let i = 1; i < data.length; i++) {
        const dx = spacing * 0.32
        ctx.bezierCurveTo(
          x(i - 1) + dx,
          y(data[i - 1][key]),
          x(i) - dx,
          y(data[i][key]),
          x(i),
          y(data[i][key]),
        )
      }
      ctx.lineWidth = 2.7
      ctx.stroke()
      if (keys.length === 1) {
        const gradient = ctx.createLinearGradient(0, 0, 0, baseline)
        gradient.addColorStop(0, 'rgba(49,113,255,.25)')
        gradient.addColorStop(1, 'rgba(49,113,255,.015)')
        ctx.lineTo(x(data.length - 1), baseline)
        ctx.lineTo(x(0), baseline)
        ctx.fillStyle = gradient
        ctx.fill()
      }
      data.forEach((d, i) => {
        if ((data.length > 20 || keys.length > 1) && i !== focus && data.length > 1) return
        ctx.beginPath()
        ctx.arc(x(i), y(d[key]), i === focus ? 5 : 3.2, 0, Math.PI * 2)
        ctx.fillStyle = 'white'
        ctx.fill()
        ctx.lineWidth = 2
        ctx.stroke()
      })
    })
    tooltip.hidden = focus < 0
    if (focus >= 0) {
      const d = data[focus]
      const label = d.start === d.end ? date(d.start) : date(d.start) + ' — ' + date(d.end)
      tooltip.textContent = [
        label,
        ...keys.map((k) => (tones[k] || (k === 'total' ? 'Публикаций' : 'Источников')) + '  ' + d[k]),
      ].join('\n')
      tooltip.style.left = Math.max(0, Math.min(x(focus) - 90, w - tooltip.offsetWidth)) + 'px'
    }
  }
  const highlight = (i) => {
    focus = Math.min(data.length - 1, Math.max(-1, i))
    paint()
  }
  canvas.onpointermove = (e) => highlight(Math.max(0, Math.round((e.offsetX - x(0)) / spacing)))
  canvas.onpointerleave = canvas.onblur = () => highlight(-1)
  canvas.onkeydown = (e) => {
    if (e.key === 'ArrowRight') highlight(focus + 1)
    if (e.key === 'ArrowLeft') highlight(focus - 1)
  }
  observer = new ResizeObserver(paint)
  observer.observe(canvas)
  paint()
}
