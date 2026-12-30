import { api } from './api.js'
import { modal, show } from './forms.js'
import { esc, icon, option } from './ui.js'

const roles = { user: 'Сотрудник', admin: 'Администратор' }
const profile = document.querySelector('#profile')
let me
let users

export async function initProfile() {
  const { user } = await api('auth/session')
  if (!user) return location.replace('/login')
  me = user
  // A different tab may have signed out or switched users.
  async function checkSession() {
    const { user } = await api('auth/session')
    if (!user || user.id !== me.id || user.role !== me.role) location.reload()
  }
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) checkSession()
  })
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) checkSession()
  })
  const initials = user.name
    .split(/\s+/)
    .slice(0, 2)
    .map((s) => s[0])
    .join('')
    .toUpperCase()
  const usersLink = user.role === 'admin' ? `<button data-action="users" class="plain">${icon('objects')}Пользователи</button>` : ''
  document.querySelector('#create').insertAdjacentHTML('beforebegin', usersLink)
  profile.innerHTML = `<summary aria-label="Профиль" title="${esc(user.name)}"><span>${esc(initials)}</span>${icon('down', 15)}</summary>
    <div class="profile-box">
      <div><b>${esc(user.name)}</b><small>${roles[user.role]} · ${esc(user.username)}</small></div>
      ${usersLink}
      <button data-action="password">${icon('lock')}Сменить пароль</button>
      <button data-action="logout">${icon('logout')}Выйти</button>
    </div>`
  profile.hidden = false
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#profile summary')) profile.open = false
  })
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') profile.open = false
  })
}

const passwordField = (label, required = true) => `<label>${label}
  <input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="256"
    ${required ? 'required' : ''} placeholder="Не менее 12 символов"></label>`
const controls = (back, submit) => `<footer><button type="button" data-action="${back}">Отмена</button>
  <button class="primary" type="submit">${submit}</button></footer>`

async function directory() {
  users = await api('admin/users')
  const rows = users
    .map((u) => {
      const time = u.last_login
        ? new Date(u.last_login * 1000).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
        : 'Ещё не входил'
      return `<tr>
      <td><b>${esc(u.name)}</b><small>${esc(u.username)}</small></td>
      <td>${roles[u.role]}</td>
      <td><span class="badge ${u.active ? 'positive' : 'unknown'}">${u.active ? 'Активен' : 'Заблокирован'}</span></td>
      <td>${time}</td>
      <td>${u.id === me.id ? 'Вы' : `<button class="link" data-action="editUser" data-uid="${u.id}">Изменить</button>`}</td>
    </tr>`
    })
    .join('')
  show(
    'Пользователи',
    `<div class="scroll"><table class="user-list">
    <thead><tr><th>Имя и логин</th><th>Роль</th><th>Доступ</th><th>Последний вход</th><th></th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <footer><button class="primary" data-action="addUser">${icon('plus')}Добавить пользователя</button></footer>`,
    true,
  )
}

function editor(user) {
  const rolesList = Object.entries(roles)
    .map(([v, n]) => option(v, n, user?.role || 'user'))
    .join('')
  const fields = user
    ? `<label class="check"><input type="checkbox" name="active" ${user.active ? 'checked' : ''}>Доступ разрешён</label>
    ${passwordField('Новый пароль', false)}<small>Оставьте поле пустым, чтобы сохранить текущий пароль. Изменения завершат сеанс пользователя.</small>`
    : passwordField('Пароль')
  show(
    user ? 'Изменить доступ' : 'Новый пользователь',
    `<form id="user-editor" data-id="${user?.id || ''}">
    ${
      user
        ? `<h3>${esc(user.name)} · ${esc(user.username)}</h3>`
        : `
      <label>Имя и фамилия<input name="name" required minlength="2" maxlength="160" autocomplete="off"></label>
      <label>Логин<input name="username" required pattern="[A-Za-z0-9._\\-]{3,48}" maxlength="48" autocomplete="off"></label>
      <small>От 3 символов. Латиница, цифры, точка, дефис или подчёркивание.</small>`
    }
    <label>Роль<select name="role">${rolesList}</select></label>
    ${fields}${controls('users', user ? 'Сохранить' : 'Создать')}
  </form>`,
  )
}

export const accountActions = {
  users: directory,
  addUser: () => editor(),
  editUser: (button) => editor(users.find((u) => u.id === Number(button.dataset.uid))),
  password: () =>
    show(
      'Сменить пароль',
      `<form id="change-password">
    <label>Текущий пароль<input name="current" type="password" autocomplete="current-password" maxlength="256" required></label>
    ${passwordField('Новый пароль')}
    <label>Повторите новый пароль<input type="password" name="confirm" autocomplete="new-password" maxlength="256" required></label>
    ${controls('close', 'Изменить пароль')}</form>`,
    ),
  logout: async () => {
    await api('auth/logout', {})
    location.replace('/login')
  },
}

export async function saveUser(form, fields) {
  if (form.id === 'change-password') {
    if (fields.password !== fields.confirm) throw Error('Пароли не совпадают')
    await api('auth/password', { current: fields.current, password: fields.password })
    modal.close()
    return
  }
  if (form.dataset.id) {
    fields.active = form.elements.active.checked
    if (!fields.password) delete fields.password
    await api('admin/users/' + form.dataset.id, fields, 'PATCH')
  } else {
    await api('admin/users', fields)
  }
  await directory()
}
