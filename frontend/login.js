import { api } from './api.js'
import { icon } from './ui.js'

const form = document.querySelector('#login')
const message = document.querySelector('#error')
const reveal = document.querySelector('#reveal')
const password = form.elements.password
const submit = form.querySelector('[type=submit]')

function signal() {
  const canvas = document.querySelector('#signal')
  const ctx = canvas.getContext('2d')
  const scale = window.devicePixelRatio || 1
  const w = canvas.clientWidth
  const h = canvas.clientHeight
  canvas.width = w * scale
  canvas.height = h * scale
  ctx.scale(scale, scale)
  for (let i = 0; i < 52; i++) {
    const t = i / 51
    ctx.beginPath()
    ctx.moveTo(-2, h * (0.27 + t * 0.58))
    ctx.bezierCurveTo(
      w * 0.25,
      h * (1.14 - t * 0.6),
      w * 0.38,
      h * (0.12 + t * 0.9),
      w * 0.63,
      h * (0.48 + t * 0.28),
    )
    ctx.bezierCurveTo(
      w * 0.83,
      h * (0.76 - t * 0.51),
      w * 0.89,
      h * (0.14 + t * 0.32),
      w + 2,
      h * (0.08 + t * 0.42),
    )
    ctx.strokeStyle = `rgba(153,222,255,${0.23 + t * 0.55})`
    ctx.lineWidth = 0.9
    ctx.stroke()
  }
}
new ResizeObserver(signal).observe(document.querySelector('#signal'))
reveal.innerHTML = icon('eye')
reveal.onclick = () => {
  const visible = password.type === 'text'
  password.type = visible ? 'password' : 'text'
  reveal.setAttribute('aria-label', visible ? 'Показать пароль' : 'Скрыть пароль')
  reveal.innerHTML = icon(visible ? 'eye' : 'eyeOff')
}

async function start() {
  const { setup, user } = await api('auth/session')
  if (user) return location.replace('/')
  if (setup) {
    form.querySelector('h1').textContent = 'Первый администратор'
    document.title = 'Первый вход · Медиамониторинг ТюмГУ'
    for (const id of ['intro', 'full-name', 'repeat', 'hint']) document.getElementById(id).hidden = false
    form.elements.name.required = true
    form.elements.confirm.required = true
    password.autocomplete = 'new-password'
    password.minLength = 12
    password.placeholder = 'Не менее 12 символов'
    submit.textContent = 'Создать администратора'
  }
  form.hidden = false
  form.onsubmit = async (event) => {
    event.preventDefault()
    message.textContent = ''
    const data = { username: form.elements.username.value, password: password.value }
    if (setup) {
      if (data.password !== form.elements.confirm.value) {
        message.textContent = 'Пароли не совпадают'
        return
      }
      data.name = form.elements.name.value
    }
    submit.disabled = true
    try {
      await api(setup ? 'auth/setup' : 'auth/login', data)
      location.replace('/')
    } catch (error) {
      message.textContent = error.message
      submit.disabled = false
    }
  }
}
start().catch(() => {
  message.textContent = 'Сервер недоступен. Обновите страницу для повторного входа.'
})
