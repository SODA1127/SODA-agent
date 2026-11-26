/** Login gate is skipped when built with VITE_AUTH=off (plain `vite dev`, e2e). */
export const authDisabled = import.meta.env.VITE_AUTH === 'off'

export type LoginResult = 'ok' | 'invalid' | 'rate_limited' | 'error'

export async function fetchSession(): Promise<boolean> {
  const res = await fetch('/api/session', { credentials: 'same-origin', headers: { accept: 'application/json' } })
  if (!res.ok) return false
  const type = res.headers.get('content-type') ?? ''
  // Without a Worker (e.g. `vite preview`), /api/session falls back to index.html.
  if (!type.includes('application/json')) return false
  const body = (await res.json()) as { authenticated?: boolean }
  return body.authenticated === true
}

export async function login(password: string): Promise<LoginResult> {
  try {
    const res = await fetch('/api/login', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ password }),
    })
    if (res.ok) return 'ok'
    if (res.status === 401) return 'invalid'
    if (res.status === 429) return 'rate_limited'
    return 'error'
  } catch {
    return 'error'
  }
}

export async function logout(): Promise<void> {
  await fetch('/api/logout', { method: 'POST', credentials: 'same-origin' })
}
