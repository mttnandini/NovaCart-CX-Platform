import { useState, type FormEvent } from 'react'
import { api, formatDate, json, query, useApi, type Filters, type Point, type RiskPrediction, type Role } from './api'
import { Chart, DataTable, Empty, ErrorMessage, Panel, Resource } from './components'

const statuses = ['Received', 'Processing', 'Dispatched', 'Delivered', 'Delayed']
const riskLevels = ['High', 'Below cutoff', 'Not available']
const pageSize = 25
const percent = (value: number) => (value * 100).toFixed(1) + '%'

type Cutoff = { warehouse_id: string; cutoff: string; timezone: string }
type Order = {
  order_id: string; customer_id?: string; order_date?: string; promised_date?: string; carrier?: string; region?: string
  status: string; status_reason: string; actual_outcome: string; risk_level: string; prediction: RiskPrediction | null
  prediction_note?: string; first_seen: string | null; simulated: boolean; alert_opened: string | null
  recommended_action: string; can_draft: boolean; warehouse_cutoff: Partial<Cutoff> & { status: string; detail: string }
}
type OrdersResult = {
  items: Order[]; total: number; scored: number; high_risk: number; threshold: number
  active_alerts: number; simulated_alerts: number; options: Record<'carrier' | 'region', string[]>
  order_stage: { status: string; reason: string }; trend: Point[]; warehouse_cutoffs: Cutoff[]
  alerts: { order_id: string; opened_at: string; recommendation: string }[]
}

export function Orders({ role, revision, refresh, publicDemo }: { role: Role; revision: number; refresh: () => void; publicDemo?: boolean }) {
  const [filters, setFilters] = useState<Filters>({})
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState('')
  const result = useApi<OrdersResult>('/orders?' + query({ ...filters, page: String(page), size: String(pageSize) }), role, revision)
  const [choices, setChoices] = useState<OrdersResult['options']>({ carrier: [], region: [] })
  const options = result.data?.options ?? choices
  function change(key: string, value: string) {
    setChoices(options)
    setFilters(previous => ({ ...previous, [key]: value }))
    setPage(1)
    setSelected('')
  }

  return <>
    <div className="filters">
      <label>Order date from<input type="date" value={filters.start || ''} onChange={e => change('start', e.target.value)}/></label>
      <label>Order date to<input type="date" value={filters.end || ''} onChange={e => change('end', e.target.value)}/></label>
      {([
        ['risk_level', 'Risk level', riskLevels], ['status', 'Order status', statuses],
        ['carrier', 'Carrier', options.carrier], ['region', 'Destination region', options.region],
      ] as const).map(([key, label, values]) => <label key={key}>{label}<select value={filters[key] || ''} onChange={e => change(key, e.target.value)}>
        <option value="">All</option>{values.map(value => <option key={value}>{value}</option>)}
      </select></label>)}
      <label>Origin<select value={filters.origin || 'all'} onChange={e => change('origin', e.target.value)}>
        <option value="all">All orders</option><option value="imported">CSV imports</option><option value="simulated">Simulated</option>
      </select></label>
      <button className="button subtle" onClick={() => { setFilters({}); setPage(1); setSelected('') }}>Clear filters</button>
    </div>
    <Resource state={result}>{data => {
      const order = data.items.find(row => row.order_id === selected)
      return <>
        <div className="metric-grid">
          {([['Orders', data.total], ['Scored orders', data.scored], ['High risk', data.high_risk],
            ['Active internal alerts', data.active_alerts]] as const).map(([name, count]) =>
            <div className="panel metric" key={name}><h2>{name}</h2><strong>{count}</strong></div>)}
        </div>
        <Panel title="Order-stage estimate" detail={data.order_stage.status}>
          <div className="panel-body"><p>{data.order_stage.reason}</p></div>
        </Panel>
        <Panel title="Imported orders" detail={'Risk cutoff ' + percent(data.threshold) +
          '. The 10% default is provisional. Lifecycle is inferred from imported order events and promised dates.'}>
          <DataTable headers={['Order ID', 'Customer ID', 'Order date', 'Promised date', 'Carrier', 'Destination region', 'Predicted risk', 'Current status', 'Recommended action']}
            rows={data.items.map(row => [
              <div><button className="text-button" onClick={() => setSelected(row.order_id)}>{row.order_id}</button>
                {row.simulated && <div className="muted">Simulated</div>}</div>, row.customer_id, formatDate(row.order_date),
              formatDate(row.promised_date), row.carrier, row.region,
              row.prediction ? <div>{percentageAndLevel(row)}<div className="muted">{row.prediction.source}</div></div> : 'Not available',
              row.status, row.recommended_action,
            ])}/>
          <div className="pagination"><span>Page {page} of {Math.max(1, Math.ceil(data.total / pageSize))}</span>
            <button className="button" disabled={page === 1} onClick={() => { setSelected(''); setPage(page - 1) }}>Previous</button>
            <button className="button" disabled={page * pageSize >= data.total} onClick={() => { setSelected(''); setPage(page + 1) }}>Next</button>
          </div>
        </Panel>
        {order && <OrderDetails key={order.order_id} order={order} role={role} close={() => setSelected('')}/>}
        <Panel title="Internal high-risk alerts" detail={'Open alerts for imported orders in the selected filters. ' +
          data.simulated_alerts + ' simulated alerts are tracked separately. Historical holdout scores do not open alerts.'}>
          <DataTable headers={['Order ID', 'Alert opened', 'Recommended action']}
            rows={data.alerts.map(alert => [alert.order_id, new Date(alert.opened_at).toLocaleString(), alert.recommendation])}/>
        </Panel>
        <Panel title="High-risk orders by order month" detail="Uses the current scores and selected filters.">
          <Chart data={data.trend} line/>
        </Panel>
        <OrderSettings key={data.threshold} data={data} role={role} refresh={refresh} editable={role === 'admin' && !publicDemo}/>
      </>
    }}</Resource>
  </>
}

function percentageAndLevel(order: Order) {
  return order.prediction ? percent(order.prediction.probability) + ' · ' + order.risk_level : 'Not available'
}

function OrderDetails({ order, role, close }: { order: Order; role: Role; close: () => void }) {
  const [requested, setRequested] = useState(false)
  const draft = useApi<{ text: string }>(requested ? '/orders/' + encodeURIComponent(order.order_id) + '/draft' : null, role)
  return <Panel title={'Order ' + order.order_id} detail={order.status + ' · ' + order.status_reason}>
    <div className="panel-body stack">
      <div><button className="button" onClick={close}>Close order details</button></div>
      <p>{order.simulated ? 'Simulated order' : 'CSV import'}{order.first_seen && ' · First tracked ' + new Date(order.first_seen).toLocaleString()}</p>
      <p><strong>Dispatch-stage risk</strong> · {percentageAndLevel(order)}{order.prediction && ' · ' + order.prediction.source}</p>
      {order.prediction && <p>Model {order.prediction.model_version}
        {order.prediction.predicted_at && ' · Scored ' + new Date(order.prediction.predicted_at).toLocaleString()}</p>}
      {order.prediction_note && <p>{order.prediction_note}</p>}
      <p>Observed delivery outcome · {order.actual_outcome}</p>
      <div><strong>Warehouse dispatch cutoff · {order.warehouse_cutoff.status}</strong>
        {order.warehouse_cutoff.cutoff && <p>{order.warehouse_cutoff.warehouse_id} · {order.warehouse_cutoff.cutoff} {order.warehouse_cutoff.timezone}</p>}
        <p>{order.warehouse_cutoff.detail}</p></div>
      {order.can_draft && <div><button className="button" onClick={() => setRequested(true)} disabled={requested}>Generate customer update draft</button></div>}
      {requested && <Resource state={draft}>{data => <label>Suggested customer update. Review before using.
        <textarea rows={4} defaultValue={data.text}/></label>}</Resource>}
    </div>
  </Panel>
}

function OrderSettings({ data, role, refresh, editable }: { data: OrdersResult; role: Role; refresh: () => void; editable: boolean }) {
  const [threshold, setThreshold] = useState(String(data.threshold * 100))
  const [cutoff, setCutoff] = useState<Cutoff>({ warehouse_id: '', cutoff: '', timezone: '' })
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  async function save(event: FormEvent | null, path: string, request: RequestInit, message: string) {
    event?.preventDefault()
    if (busy) return
    setBusy(true); setError(''); setFeedback('')
    try {
      await api('/orders' + path, role, request)
      setFeedback(message)
      refresh()
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <>
    <Panel title="Risk settings" detail="This threshold controls new dispatch alerts. The dashboard uses the saved model without retraining.">
      {editable && <form className="panel-body form-row"
        onSubmit={event => save(event, '/settings', json({ high_threshold: Number(threshold) / 100 }, 'PUT'), 'Risk cutoff saved.')}>
        <label>High-risk cutoff (%)<input type="number" min="0" max="100" step="any" required value={threshold}
          onChange={event => setThreshold(event.target.value)}/></label>
        <button className="button primary" disabled={busy}>Save cutoff</button>
        <button className="button" type="button" disabled={busy} onClick={() => save(null, '/refresh', { method: 'POST' },
          'Existing imports checked against the current model.')}>Refresh predictions</button>
      </form>}
    </Panel>
    <Panel title="Warehouse dispatch cutoffs" detail="Use verified warehouse schedules. Cutoff checks are separate from the late-delivery probability.">
      {data.warehouse_cutoffs.length ? <DataTable headers={['Warehouse ID', 'Daily local cutoff', 'Time zone', ...(editable ? ['Actions'] : [])]}
        rows={data.warehouse_cutoffs.map(row => [row.warehouse_id, row.cutoff, row.timezone, ...(editable ? [
          <button className="button" disabled={busy} onClick={() => save(null, '/warehouse-cutoff/' + encodeURIComponent(row.warehouse_id),
            { method: 'DELETE' }, 'Warehouse cutoff disabled.')}>Disable</button>] : [])])}/>
        : <Empty title="Not configured" detail="Supply a warehouse cutoff time and time zone to enable cutoff checks."/>}
      {editable && <form className="panel-body form-row"
        onSubmit={event => save(event, '/warehouse-cutoff', json(cutoff, 'PUT'), 'Warehouse cutoff saved.')}>
        <label>Warehouse ID<input required maxLength={100} value={cutoff.warehouse_id}
          onChange={event => setCutoff({ ...cutoff, warehouse_id: event.target.value })}/></label>
        <label>Local cutoff time<input type="time" required value={cutoff.cutoff}
          onChange={event => setCutoff({ ...cutoff, cutoff: event.target.value })}/></label>
        <label>IANA time zone<input required maxLength={100} placeholder="America/New_York" value={cutoff.timezone}
          onChange={event => setCutoff({ ...cutoff, timezone: event.target.value })}/></label>
        <button className="button primary" disabled={busy}>Save warehouse cutoff</button>
      </form>}
    </Panel>
    {error && <ErrorMessage message={error}/>}
    {feedback && <div className="notice" role="status">{feedback}</div>}
  </>
}
