import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { api, ApiError, formatDate, type RiskPrediction, type Role } from './api'
import { DataTable, Empty, ErrorMessage, Panel } from './components'

type Tracking = {
  order_id: string; recorded_status: string | null; status: string; status_reason: string
  carrier?: string; region?: string; order_date?: string; dispatch_date?: string
  promised_date?: string; delivered_date?: string; actual_outcome: string; simulated: boolean
  risk: RiskPrediction | null; complaint_count: number; recommended_action: string
  timeline: { event: string; date: string; timestamp: string | null }[]
  from_csv: true | null; sources: { filename: string; created: string; source_date: string | null }[]
  latest_source_date: string | null; latest_source_date_basis: string | null; refreshed_at: string
}

export function OrderTracking({ role, revision }: { role: Role; revision: number }) {
  const [input, setInput] = useState('')
  const [lookup, setLookup] = useState<{ id: string } | null>(null)
  const [data, setData] = useState<Tracking | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!lookup) return
    const orderId = lookup.id
    let request: AbortController | undefined
    async function refresh() {
      if (document.hidden || request) return
      const controller = new AbortController()
      request = controller
      setBusy(true)
      try {
        const detail = await api<Tracking>('/order-tracking?order_id=' + encodeURIComponent(orderId), role,
          { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]) })
        if (!controller.signal.aborted) { setData(detail); setError('') }
      } catch (err) {
        if (!controller.signal.aborted) {
          if (err instanceof ApiError && err.status === 404) setData(null)
          setError(err instanceof TypeError ? 'Could not reach the workspace. Try again when the connection returns.' :
            err instanceof Error && err.name === 'TimeoutError' ? 'The lookup timed out. Try again.' : (err as Error).message)
        }
      } finally {
        if (request === controller) request = undefined
        if (!controller.signal.aborted) setBusy(false)
      }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 30_000)
    function visibilityChanged() {
      if (document.hidden) {
        request?.abort()
        request = undefined
        setBusy(false)
      } else void refresh()
    }
    document.addEventListener('visibilitychange', visibilityChanged)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', visibilityChanged)
      request?.abort()
    }
  }, [lookup, role, revision])

  return <>
    <Panel title="Find an order" detail="Enter an exact order ID from your workspace. Results refresh every 30 seconds while this page is visible.">
      <form className="panel-body form-row" onSubmit={event => {
        event.preventDefault()
        const id = input.trim()
        if (!id) return
        if (lookup?.id !== id) setData(null)
        setError(''); setLookup({ id })
      }}>
        <label className="grow">Order ID<input type="search" maxLength={200} value={input}
          onChange={event => setInput(event.target.value)} placeholder="Enter order ID"/></label>
        <button className="button primary" disabled={!input.trim()}><Search size={16}/>Find order</button>
      </form>
    </Panel>
    {error && <ErrorMessage message={data ? error + ' Showing the last successful lookup.' : error}/>}
    {busy && !data && <div className="notice" role="status">Looking up the published order…</div>}
    {data && <>
      <Panel title={data.order_id} detail={data.simulated ? 'Synthetic demo order' : 'Published workspace order'}>
        <div className="panel-body stack">
          <strong>{data.status}</strong>
          <p>{data.recorded_status ? 'Latest imported status · ' + data.recorded_status + '. ' : 'Imported status unavailable. '}
            {data.status_reason}</p>
          <dl className="metadata">{Object.entries({
            Carrier: data.carrier || 'Unavailable', 'Shipping region': data.region || 'Unavailable',
            'Order date': formatDate(data.order_date), 'Dispatch date': formatDate(data.dispatch_date),
            'Promised delivery date': formatDate(data.promised_date), 'Actual delivery date': formatDate(data.delivered_date),
            'Linked complaints': data.complaint_count, 'Observed outcome': data.actual_outcome,
            'Suggested action': data.recommended_action,
          }).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
          <p>{data.risk ? <><strong>{(data.risk.probability * 100).toFixed(1)}% predicted late risk</strong>
            {' · '}{data.risk.source}</> : 'Delivery-risk score unavailable for this order.'}</p>
        </div>
      </Panel>
      <Panel title="Shipment timeline" detail="Recorded shipment milestones only. The promised date is shown above as a commitment.">
        {data.timeline.length ? <ol className="timeline">{data.timeline.map(event =>
          <li key={event.event}><strong>{event.event}</strong><small>{event.timestamp
            ? event.timestamp.replace('T', ' ') : formatDate(event.date) + ' · Date only'}</small></li>)}</ol> :
          <Empty title="No dated shipment milestones" detail="The imported record has no order, dispatch, or delivery dates."/>}
      </Panel>
      <Panel title="Tracking source">
        <div className="panel-body stack">
          <p>Last data refresh · {new Date(data.refreshed_at).toLocaleString()}</p>
          <p>Latest available source record date · {data.latest_source_date ? formatDate(data.latest_source_date) : 'Unavailable'}
            {data.latest_source_date_basis && ' · ' + data.latest_source_date_basis}</p>
          <p>{data.from_csv ? 'From imported CSV records.' : 'The original CSV source is unavailable for this record.'}</p>
        </div>
        {data.sources.length > 0 && <DataTable headers={['Source file', 'Declared source date', 'Imported at']}
          rows={data.sources.map(source => [source.filename, formatDate(source.source_date ?? undefined), new Date(source.created).toLocaleString()])}/>}
      </Panel>
    </>}
  </>
}
