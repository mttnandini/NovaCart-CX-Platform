import { lazy, Suspense, useState, type MouseEvent, type ReactNode } from 'react'
import { ArrowDownToLine, CircleAlert, Database, Inbox } from 'lucide-react'
import { formatDate, statuses, urgencies, workspaceAuthorization } from './api'
import type { Activity, Filters, Point } from './api'

const ChartPlot = lazy(() => import('./ChartPlot'))

export function Empty({ title, detail, children }: { title: string; detail?: string; children?: ReactNode }) {
  return <div className="empty"><span className="empty-icon"><Inbox size={20}/></span><strong>{title}</strong>{detail && <p>{detail}</p>}{children}</div>
}

export function Resource<T>({ state, children }: {
  state: { data: T | null; loading: boolean; error: string }; children: (data: T) => ReactNode
}) {
  if (state.loading) return <div className="notice" role="status">Loading…</div>
  if (state.error) return <ErrorMessage message={state.error}/>
  return state.data !== null ? children(state.data) : null
}

export function ErrorMessage({ message }: { message: string }) {
  return <div className="notice error" role="alert"><CircleAlert size={17}/>{message}</div>
}

export function Panel({ title, detail, children }: { title: string; detail?: string; children: ReactNode }) {
  return <section className="panel"><header><h2>{title}</h2>{detail && <p>{detail}</p>}</header>{children}</section>
}

export function Chart({ data, line }: { data: Point[]; line?: boolean }) {
  if (!data.some(point => point.count)) return <Empty title="No data to display" detail="Matching records will appear here."/>
  return <Suspense fallback={<div className="notice" role="status">Loading chart…</div>}><ChartPlot data={data} line={line}/></Suspense>
}

export function DataTable({ headers, rows }: { headers: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return <Empty title="No records found"/>
  return <div className="table-scroll"><table><thead><tr>{headers.map(name => <th scope="col" key={name}>{name}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>{row.map((value, i) => <td key={i}>{value ?? '—'}</td>)}</tr>)}</tbody>
  </table></div>
}

export function FilterBar({ values, set, options, search }: {
  values: Filters; set: (value: Filters) => void; options?: Record<string, string[]>; search?: boolean
}) {
  function change(key: string, value: string) { set({ ...values, [key]: value }) }
  return <div className="filters">
    {search && <label className="search-label">Search<input type="search" placeholder="Ticket, order, customer or text" value={values.q || ''} onChange={e => change('q', e.target.value)}/></label>}
    <label>From<input type="date" value={values.start || ''} onChange={e => change('start', e.target.value)}/></label>
    <label>To<input type="date" value={values.end || ''} onChange={e => change('end', e.target.value)}/></label>
    {Object.entries({ category: options?.category, urgency: urgencies, region: options?.region, carrier: options?.carrier, status: statuses }).map(([key, list]) =>
      <label key={key} className="capitalize">{key}<select value={values[key] || ''} onChange={e => change(key, e.target.value)}>
        <option value="">All</option>{list?.map(value => <option key={value}>{value}</option>)}
      </select></label>)}
    <button className="button subtle" onClick={() => set({})}>Clear</button>
  </div>
}

export function Badge({ value }: { value: string }) {
  return <span className={['badge', value.toLowerCase()].join(' ')}>{value}</span>
}

export function Timeline({ entries }: { entries: Activity[] }) {
  if (!entries.length) return <Empty title="No activity recorded"/>
  return <ol className="timeline">{entries.map((entry, i) => <li key={i}>
    <strong>{entry.kind}</strong><small>{formatDate(entry.created)} · {new Date(entry.created).toLocaleTimeString()} · {entry.ticket_id}</small>
    {Object.entries(entry.data).map(([key, value]) => <div className="activity-detail" key={key}>
      <span>{key}</span> {typeof value === 'object' && value && 'from' in value && 'to' in value
        ? <>{String(value.from || 'Unassigned')} to {String(value.to || 'Unassigned')}</> : String(value)}
    </div>)}
  </li>)}</ol>
}

export function Download({ href, children }: { href: string; children: ReactNode }) {
  const [error, setError] = useState('')
  async function download(event: MouseEvent<HTMLAnchorElement>) {
    const authorization = workspaceAuthorization()
    if (!authorization) return
    event.preventDefault(); setError('')
    try {
      const response = await fetch('/api' + href, { headers: { Authorization: authorization } })
      if (!response.ok) throw new Error('Download failed. Check access and retry.')
      const url = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = url
      link.download = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1] ?? 'novacart-export'
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch {
      setError('Download failed. Check access and retry.')
    }
  }
  return <><a className="button" href={'/api' + href} download onClick={download}><ArrowDownToLine size={16}/>{children}</a>
    {error && <span role="alert">{error}</span>}</>
}

export function DataNotice({ onImport }: { onImport?: () => void }) {
  return <div className="data-notice"><span className="empty-icon"><Database size={18}/></span><div><strong>Connect your NovaCart data</strong><p>Import feedback and order CSVs to populate the dashboard and ticket queue.</p></div>
    {onImport && <button className="button primary" onClick={onImport}>Import data</button>}</div>
}
