export async function api(path, body, method = body ? 'POST' : 'GET') {
  const response = await fetch('/api/v1/' + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    if (response.status === 401 && path !== 'auth/login') location.replace('/login')
    const { detail } = await response.json().catch(() => ({}))
    throw Error(typeof detail === 'string' ? detail : 'Проверьте параметры запроса')
  }
  if (response.status === 204) return
  return path === 'reports/docx' ? response.blob() : response.json()
}
