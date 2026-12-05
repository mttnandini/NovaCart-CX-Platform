import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { api, setWorkspaceToken, useApi } from './api'

type PrivateConfig = { mode: 'private'; url: string; publishable_key: string }
type Config = PrivateConfig | { mode: 'local' | 'demo' }
type Account = { id: string; email: string }
type Workspace = (publicDemo: boolean, account?: Account, signOut?: () => void) => ReactNode

export function WorkspaceEntry({ children }: { children: Workspace }) {
  const config = useApi<Config>('/auth/config', 'agent')
  if (!config.data) return <main className="main" aria-live="polite">{config.error || 'Loading workspace…'}</main>
  if (config.data.mode === 'private') return <PrivateWorkspace config={config.data}>{children}</PrivateWorkspace>
  return children(config.data.mode === 'demo')
}

function PrivateWorkspace({ config, children }: { config: PrivateConfig; children: Workspace }) {
  const storageKey = 'novacart-session:' + config.url
  const [restoring, setRestoring] = useState(true)
  const [account, setAccount] = useState<Account>()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  function signOut() {
    setWorkspaceToken('')
    sessionStorage.removeItem(storageKey)
    setAccount(undefined)
  }

  useEffect(() => {
    const controller = new AbortController()
    function accessLost(event: Event) {
      setWorkspaceToken('')
      sessionStorage.removeItem(storageKey)
      setAccount(undefined)
      setError((event as CustomEvent<number>).detail === 403
        ? 'This account does not have access to the private workspace.'
        : 'Your session expired. Sign in again.')
    }
    window.addEventListener('novacart-access-lost', accessLost)
    const token = sessionStorage.getItem(storageKey)
    if (token) {
      setWorkspaceToken(token)
      api<Account>('/auth/me', 'agent', { signal: controller.signal })
        .then(user => { if (!controller.signal.aborted) setAccount(user) })
        .catch(err => {
          if (controller.signal.aborted) return
          setWorkspaceToken('')
          sessionStorage.removeItem(storageKey)
          setError(err instanceof Error ? err.message : 'Sign in again.')
        })
        .finally(() => { if (!controller.signal.aborted) setRestoring(false) })
    } else {
      setRestoring(false)
    }
    return () => {
      controller.abort()
      window.removeEventListener('novacart-access-lost', accessLost)
    }
  }, [storageKey])

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    const form = event.currentTarget
    const fields = new FormData(form)
    setPending(true)
    setError('')
    try {
      const response = await fetch(config.url + '/auth/v1/token?grant_type=password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', apikey: config.publishable_key },
        body: JSON.stringify({ email: String(fields.get('email')).trim(), password: fields.get('password') }),
        signal: AbortSignal.timeout(15_000),
      })
      if (!response.ok) {
        if (response.status === 429) throw new Error('Too many attempts. Wait before trying again.')
        if (response.status >= 500) throw new Error('Sign-in is temporarily unavailable.')
        throw new Error('Sign-in failed. Check your email and password.')
      }
      const { access_token: token } = await response.json()
      if (typeof token !== 'string' || !token) throw new Error('The sign-in service did not return a session.')
      setWorkspaceToken(token)
      const user = await api<Account>('/auth/me', 'agent')
      sessionStorage.setItem(storageKey, token)
      form.reset()
      setAccount(user)
    } catch (err) {
      signOut()
      setError(err instanceof Error ? err.message : 'Sign-in failed.')
    } finally {
      setPending(false)
    }
  }

  if (restoring) return <main className="main" role="status">Checking your session…</main>
  if (account) return children(false, account, signOut)
  return <main className="main sign-in">
    <section className="welcome-card">
      <h1>Sign in to NovaCart</h1>
      <form className="stack" onSubmit={signIn}>
        <label>Email<input name="email" type="email" autoComplete="username" required/></label>
        <label>Password<input name="password" type="password" autoComplete="current-password" required/></label>
        {error && <p role="alert">{error}</p>}
        <button className="button primary" disabled={pending}>{pending ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </section>
  </main>
}
