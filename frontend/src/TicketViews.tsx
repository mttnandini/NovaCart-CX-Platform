import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { api, formatDate, json, query, statuses, useApi } from './api'
import type { Filters, Overview, Role, Ticket } from './api'
import { Badge, Chart, DataTable, ErrorMessage, FilterBar, Panel, Resource, Timeline } from './components'

type Draft = { id: string; category: string; text: string }
type QueueMode = 'tickets' | 'urgent' | 'intelligence' | 'responses'
type Props = {
  mode: QueueMode; role: Role; revision: number; refresh: () => void; openTicket: (ident: string) => void; publicDemo?: boolean
}

export function Queue({ mode, role, revision, refresh, openTicket, publicDemo }: Props) {
  const [filters, setFilters] = useState<Filters>({})
  const [page, setPage] = useState(1)
  const [ids, setIds] = useState<string[]>([])
  const [review, setReview] = useState(false)
  const [archived, setArchived] = useState(false)
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [approved, setApproved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const overview = useApi<Overview>('/overview', role, revision)
  const params = { ...filters, page: String(page), urgent: String(mode === 'urgent'), review: String(mode === 'intelligence' && review),
    archived: String(mode === 'tickets' && archived) }
  const tickets = useApi<{ items: Ticket[]; total: number }>('/tickets?' + query(params), role, revision)
  const model = useApi<{ model: string }>(mode === 'intelligence' ? '/evaluation' : null, role, revision)
  const selectable = mode === 'responses' || (mode === 'intelligence' && !publicDemo)
  const maximum = mode === 'responses' ? 5 : 100
  function select(ident: string) {
    setIds(ids.includes(ident) ? ids.filter(id => id !== ident) : [...ids, ident])
    setDrafts([]); setApproved(false); setMessage('')
  }
  async function run(kind: 'intelligence' | 'draft' | 'simulate') {
    setBusy(true); setError(''); setMessage('')
    try {
      if (kind === 'draft') {
        setDrafts(await api<Draft[]>('/responses/draft', role, json({ ids }))); setApproved(false)
      } else if (kind === 'intelligence') {
        const result = await api<Ticket[]>('/intelligence', role, json({ ids }))
        setMessage(result.length + ' tickets processed. Open a ticket to review its classification and recommendation.')
        refresh()
      } else {
        const result = await api<{ simulated: number }>('/responses/simulate', role, json({ drafts, approved }))
        setMessage(result.simulated + ' responses approved and logged as simulated.')
        setDrafts([]); setIds([]); setApproved(false); refresh()
      }
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <>
    {mode === 'intelligence' && <Resource state={model}>{data => <div className="notice">{data.model}. Ticket details identify the source and show the urgency explanation.</div>}</Resource>}
    {mode === 'intelligence' && <Resource state={overview}>{data => <div className="dashboard-grid">
      <Panel title="Complaint categories" detail="Active complaints across the workspace."><Chart data={data.category.slice(0, 10)}/></Panel>
      <Panel title="Complaint urgency" detail="Active complaints across the workspace."><Chart data={data.urgency}/></Panel>
    </div>}</Resource>}
    <FilterBar values={filters} options={overview.data?.options} search set={value => { setFilters(value); setPage(1) }}/>
    <Panel title={mode === 'urgent' ? 'Unresolved high-priority tickets' : archived ? 'Archived complaint tickets' : 'Complaint queue'}>
      {mode === 'tickets' && <div className="panel-body"><label className="check">
        <input type="checkbox" checked={archived} onChange={e => { setArchived(e.target.checked); setPage(1) }}/>Show archived tickets
      </label></div>}
      {(selectable || mode === 'intelligence') && <div className="panel-body button-row">
        {selectable && <>
        <button className="button primary" disabled={busy || !ids.length} onClick={() => run(mode === 'responses' ? 'draft' : 'intelligence')}>
          {busy ? 'Working…' : mode === 'responses' ? 'Generate drafts' : 'Process selected'}
        </button>
        <span className="muted">{ids.length} of {maximum} selected</span>
        {ids.length > 0 && <button className="button subtle" disabled={busy} onClick={() => { setIds([]); setDrafts([]); setApproved(false) }}>Clear selection</button>}
        </>}
        {mode === 'intelligence' && <label className="check"><input type="checkbox" checked={review} onChange={e => { setReview(e.target.checked); setPage(1) }}/>Needs review</label>}
      </div>}
      <Resource state={tickets}>{data => <>
        {mode === 'urgent' && data.total === 0 && <div className="panel-body">
          <p>No unresolved high-priority complaints match this view. Open Tickets to review the full queue.</p>
        </div>}
        <DataTable headers={[...(selectable ? ['Select'] : []), 'Ticket', 'Category', 'Urgency', 'Status', 'Date',
          ...(mode === 'urgent' ? ['Customer', 'Order', 'Urgency reason', 'Recommended action'] : ['Region', 'Carrier', 'Assignee'])]}
          rows={data.items.map(ticket => [
            ...(selectable ? [<input aria-label={'Select ' + ticket.id} type="checkbox" checked={ids.includes(ticket.id)}
              disabled={busy || (!ids.includes(ticket.id) && ids.length >= maximum)} onChange={() => select(ticket.id)}/>] : []),
            <div><button title={ticket.text} className="text-button" onClick={() => openTicket(ticket.id)}>{ticket.id}</button>
              {ticket.repeat_complaint && <div><Badge value="Repeated complaint"/></div>}</div>, ticket.category,
            <Badge value={ticket.urgency}/>, <Badge value={ticket.status}/>, formatDate(ticket.date),
            ...(mode === 'urgent' ? [ticket.customer_id, ticket.order_id, ticket.reason, ticket.suggestion] :
              [ticket.region, ticket.carrier, ticket.assignee || 'Unassigned'])
          ])}/>
        <div className="pagination"><span>{data.total} tickets · Page {page} of {Math.max(1, Math.ceil(data.total / 20))}</span>
          <button className="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
          <button className="button" disabled={page * 20 >= data.total} onClick={() => setPage(page + 1)}>Next</button></div>
      </>}</Resource>
    </Panel>
    {error && <ErrorMessage message={error}/>}
    {message && <div className="notice" role="status">{message}</div>}
    {!!drafts.length && <Panel title="Review response drafts" detail="Drafts are grouped by complaint category. Sending is simulated locally.">
      <div className="panel-body stack">{drafts.map((draft, i) => <label key={draft.id}>{draft.category} · {draft.id}
        <textarea rows={6} disabled={busy} maxLength={8000} value={draft.text} onChange={e => {
          setDrafts(drafts.map((item, j) => j === i ? { ...item, text: e.target.value } : item)); setApproved(false)
        }}/></label>)}
        {publicDemo ? <p>Draft preview only in the public demo.</p> : role === 'admin' ? <>
          <label className="check"><input type="checkbox" checked={approved} disabled={busy} onChange={e => setApproved(e.target.checked)}/>I approve these edited responses for simulation.</label>
          <div><button className="button primary" disabled={!approved || busy || drafts.some(item => !item.text.trim())}
            onClick={() => run('simulate')}>{busy ? 'Recording…' : 'Approve and simulate sending'}</button></div>
        </> : <p>Switch to the Admin workspace to approve and simulate sending.</p>}
      </div>
    </Panel>}
  </>
}

export function TicketDrawer({ id, role, revision, refresh, close, publicDemo }: {
  id: string; role: Role; revision: number; refresh: () => void; close: () => void; publicDemo?: boolean
}) {
  const result = useApi<Ticket>('/tickets/' + encodeURIComponent(id), role, revision)
  useEffect(() => {
    const handler = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [close])
  return <div className="drawer-overlay" onClick={close}>
    <aside className="drawer" role="dialog" aria-modal="true" aria-label={'Ticket ' + id} onClick={e => e.stopPropagation()}>
      <div className="drawer-heading"><h2>Ticket {id}</h2><button className="icon-button" aria-label="Close ticket" autoFocus onClick={close}><X size={20}/></button></div>
      <Resource state={result}>{ticket => <TicketDetail key={ticket.id} ticket={ticket} role={role} refresh={refresh} publicDemo={publicDemo}/>}</Resource>
    </aside>
  </div>
}

function TicketDetail({ ticket, role, refresh, publicDemo }: { ticket: Ticket; role: Role; refresh: () => void; publicDemo?: boolean }) {
  const [status, setStatus] = useState(ticket.status)
  const [assignee, setAssignee] = useState(ticket.assignee)
  const [action, setAction] = useState(ticket.action)
  const [reviewNote, setReviewNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function save() {
    setBusy(true); setError('')
    try {
      await api('/tickets/' + encodeURIComponent(ticket.id), role,
        json({ status, assignee, ...(action !== ticket.action ? { action } : {}),
          ...(reviewNote.trim() ? { review_note: reviewNote.trim() } : {}) }, 'PATCH'))
      setReviewNote('')
      refresh()
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="stack">
    <div className="button-row"><Badge value={ticket.urgency}/><Badge value={ticket.status}/>{ticket.review && <Badge value="Needs review"/>}</div>
    <Panel title="Feedback" detail={formatDate(ticket.date)}><div className="panel-body">
      <p className="preserve-text">{ticket.text || 'No complaint text provided.'}</p>
      <dl className="metadata">{Object.entries({
        Customer: [ticket.customer_name, ticket.customer_id].filter(Boolean).join(' · '), Order: ticket.order_id,
        Region: ticket.region, Carrier: ticket.carrier, Rating: ticket.rating
      }).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value || '—'}</dd></div>)}</dl>
    </div></Panel>
    <Panel title={ticket.category} detail={'Classification source · ' + ticket.source}><div className="panel-body stack">
      <p>{ticket.reason}</p>
      {ticket.review_reason && <p>{ticket.review_reason}</p>}
      {ticket.repeat_complaint && <p>{ticket.customer_complaints || 0} active complaints for this customer · {ticket.order_complaints || 0} for this order</p>}
      {ticket.repeat_complaint && <p>Prioritize human review of the earlier contacts before deciding on next steps.</p>}
      {ticket.delivery_outcome && ticket.delivery_outcome !== 'Unknown' && <p>Recorded delivery outcome · {ticket.delivery_outcome}</p>}
      <p><strong>Recommended action</strong><br/>{ticket.suggestion}</p>
    </div></Panel>
    <Panel title="Delivery risk"><div className="panel-body stack">
      {ticket.delivery_risk ? <>
        <p><strong>{(ticket.delivery_risk.probability * 100).toFixed(1)}% predicted late risk</strong>
          {' · '}{ticket.delivery_risk.source}{ticket.delivery_risk.high_risk && ' · At or above the proposed 10% threshold'}</p>
        <p>Observed outcome · {ticket.delivery_risk.actual}</p>
        {ticket.delivery_risk.investigation && <p>{ticket.delivery_risk.investigation}</p>}
      </> : <p>{ticket.order_id ? 'Not configured for this order.' : 'This ticket has no linked order.'}</p>}
    </div></Panel>
    {publicDemo ? <Panel title="Ticket operations"><div className="panel-body">
      <p>Assigned agent · {ticket.assignee || 'Unassigned'}. Ticket changes are available in the editable workspace.</p>
    </div></Panel> : <Panel title="Ticket operations"><form className="panel-body stack" onSubmit={e => { e.preventDefault(); void save() }}>
      <div className="form-row"><label>Status<select value={status} onChange={e => setStatus(e.target.value)}>
        {statuses.map(value => <option key={value}>{value}</option>)}</select></label>
        <label>Action<select value={action} onChange={e => setAction(e.target.value)}>
          <option>Required</option><option disabled={role !== 'admin' && ticket.action !== 'Approved'}>Approved</option><option>Completed</option>
        </select></label></div>
      <label>Assigned agent<input placeholder="Agent name or identifier" maxLength={100} value={assignee} onChange={e => setAssignee(e.target.value)}/></label>
      <label>Agent review note<textarea maxLength={2000} value={reviewNote} onChange={e => setReviewNote(e.target.value)}/></label>
      {error && <ErrorMessage message={error}/>}
      <div><button className="button primary" disabled={busy || (status === ticket.status && assignee === ticket.assignee && action === ticket.action && !reviewNote.trim())}>{busy ? 'Saving…' : 'Save changes'}</button></div>
    </form></Panel>}
    <Panel title="Activity timeline"><Timeline entries={ticket.activity || []}/></Panel>
  </div>
}
