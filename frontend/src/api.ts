import { useEffect, useState } from 'react'

export type Role = 'admin' | 'agent'
export type Point = { name: string; count: number }
export type Filters = Record<string, string>
export type Dataset = {
  id: string; filename: string; kind: string; count: number; created: string; status: string
  warnings: Record<string, number | Record<string, number>>
  batch_id?: string; source_date?: string | null; mode?: string; comparison?: ExtractComparison
}
export type ExtractComparison = {
  previous_name: string | null; added: number; changed: number; duplicates: number; absent: number
  metrics: { key: string; current: number | null; previous: number | null; delta: number | null }[]
}
export type Outcome = { late: number; on_time: number; unknown: number; known: number; late_rate: number | null }
export type Delivery = Outcome & Record<'carrier' | 'region', (Outcome & { name: string })[]>
export type Activity = { ticket_id: string; kind: string; created: string; data: Record<string, unknown> }
export type RiskPrediction = {
  order_id: string; probability: number; model_version: string; predicted_at: string | null
  carrier?: string; region?: string; actual: string; source: string; high_risk: boolean; investigation: string | null
}
export type Ticket = {
  id: string; text?: string; date?: string; region?: string; carrier?: string
  order_id?: string; customer_id?: string; customer_name?: string; rating?: number
  category: string; urgency: string; status: string; assignee: string; action: string
  reason: string; suggestion: string; source: string; review: boolean; archived: boolean; activity?: Activity[]
  repeat_complaint?: boolean; customer_complaints?: number; order_complaints?: number
  review_reason?: string; delivery_outcome?: string; delivery_risk?: RiskPrediction | null
}
export type Overview = {
  feedback: number; complaints: number; rated: number; rating_average: number | null
  orders: number; latest_import: string | null; urgent_open: number; datasets: Dataset[]
  delivery: Delivery; extracts: Dataset[]; repeat_complaints: number
  outcome_patterns: { name: string; orders: number; feedback: number; rated: number;
    average_rating: number | null; tickets: number; open_tickets: number }[]
  options: Record<string, string[]>; limitations: string[]
} & Record<'urgency' | 'status' | 'date' | 'region' | 'carrier' | 'category' | 'ratings', Point[]>

export const statuses = ['New', 'Pending', 'Waiting', 'Resolved']
export const urgencies = ['High', 'Medium', 'Low']
export const query = (filters: Filters) => new URLSearchParams(Object.entries(filters).filter(([, value]) => value)).toString()
export const json = (body: unknown, method = 'POST'): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
})

let workspaceToken = ''
export function setWorkspaceToken(value: string) {
  workspaceToken = value.trim()
}

export function workspaceAuthorization() {
  return workspaceToken ? 'Bearer ' + workspaceToken : ''
}

export async function workspaceFetch(url: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers)
  const authorization = workspaceAuthorization()
  if (authorization) headers.set('Authorization', authorization)
  const response = await fetch('/api' + url, { ...options, headers })
  if (response.headers.has('WWW-Authenticate') && authorization && authorization === workspaceAuthorization()) {
    window.dispatchEvent(new CustomEvent('novacart-access-lost', { detail: response.status }))
  }
  return response
}

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message)
  }
}

export async function api<T>(url: string, role: Role, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  headers.set('x-workspace-role', role)
  const response = await workspaceFetch(url, { ...options, headers })
  const result = await response.json().catch(() => null)
  if (!response.ok || result === null) {
    const detail = result?.detail
    throw new ApiError(typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map((item) => item.msg).join(' · ')
      : 'The local API is unavailable. Check that the backend is running.', response.status)
  }
  return result
}

export function useApi<T>(url: string | null, role: Role, revision = 0) {
  const [state, setState] = useState<{ data: T | null; error: string; loading: boolean }>({
    data: null, error: '', loading: Boolean(url)
  })
  useEffect(() => {
    if (!url) {
      setState({ data: null, error: '', loading: false })
      return
    }
    const controller = new AbortController()
    setState({ data: null, error: '', loading: true })
    api<T>(url, role, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setState({ data, error: '', loading: false }) },
      (error: Error) => { if (!controller.signal.aborted) setState({ data: null, error: error.message, loading: false }) },
    )
    return () => controller.abort()
  }, [url, revision, role])
  return state
}

export const formatDate = (value?: string) => value ? new Date(value.includes('T') ? value : value + 'T00:00:00').toLocaleDateString() : '—'
