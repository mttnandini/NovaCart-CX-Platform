import { useState } from 'react'
import { Chart, DataNotice, DataTable, Download, Empty, ErrorMessage, FilterBar, Panel, Resource, Timeline } from './components'
import { api, formatDate, json, query, useApi } from './api'
import type { Filters, Overview, Point, Role, Ticket } from './api'
import { Comparison, ObservedDelivery } from './SprintViews'

type Common = { role: Role; revision: number; publicDemo?: boolean }
type Filtered = Common & { filters: Filters; setFilters: (value: Filters) => void }
export function Dashboard({ role, revision, onImport, views }: Common & {
  onImport?: () => void; views: { title: string; open: () => void }[]
}) {
  const result = useApi<Overview>('/overview', role, revision)
  const risk = useApi<{ linked: number; high_risk: number; threshold: number; status: string }>('/delivery-risk', role, revision)
  return <Resource state={result}>{data => <>
    <div className="notice">Latest successful import · {data.latest_import ? new Date(data.latest_import).toLocaleString() : 'No datasets imported'} · {data.orders} unique linked orders</div>
    <div className="metric-grid">
      {[['Total orders', data.orders, 'Unique order IDs across active imports.'],
        ['Total feedback', data.feedback, 'Unique feedback IDs from active feedback sources.'],
        ['Complaint tickets', data.complaints, 'Feedback flagged as a complaint by the source or a supported text signal.'],
        ['Urgent issues requiring action', data.urgent_open, 'High-priority complaints whose current status is unresolved.'],
        ['Average rating', data.rating_average ?? '—', 'Mean of ' + data.rated + ' feedback ratings on a 1–5 scale.']
      ].map(([title, value, label]) => <article className="metric" key={title}><h2>{title}</h2><strong>{value}</strong><p>{label}</p></article>)}
    </div>
    {!data.feedback && !data.orders && <DataNotice onImport={onImport}/>}
    {(data.feedback > 0 || data.orders > 0) && <Panel title="Explore your imported data"
      detail="These pages share the Data Hub import. Orders need order details, tickets need complaint feedback, and Urgent response shows only unresolved high-priority complaints.">
      <div className="panel-body button-row">{views.map(view =>
        <button className="button" key={view.title} onClick={view.open}>{view.title}</button>)}</div>
    </Panel>}
    <div className="dashboard-grid">
      <Panel title="Observed delivery performance" detail="Late rate uses orders with known delivery outcomes.">
        <div className="panel-body"><strong>{data.delivery.late_rate === null ? 'No known outcomes' : data.delivery.late_rate + '% late'}</strong>
          <p>{data.delivery.known} known outcomes · {data.delivery.unknown} unknown</p></div>
      </Panel>
      <Panel title="Delivery-risk predictions" detail="Predictions are separate from observed delivery outcomes.">
        <Resource state={risk}>{summary => <div className="panel-body">
          <strong>{summary.linked ? summary.high_risk + ' high risk of ' + summary.linked + ' scored' : summary.status}</strong>
          {summary.linked > 0 && <p>Cutoff {(summary.threshold * 100).toFixed(1)}%. See Delivery risk for the prediction sources.</p>}
        </div>}</Resource>
      </Panel>
    </div>
    <div className="dashboard-grid">
      <Panel title="Complaint trend" detail="Each point counts complaints on the imported feedback date. Unknown means the date was unavailable."><Chart data={data.date} line/></Panel>
      <Panel title="Ticket status" detail="Counts active complaint tickets by current workspace status, including manual changes."><Breakdown values={data.status}/></Panel>
      <Panel title="Complaint categories" detail="Counts complaints by imported, rule-based or classifier category, in descending volume."><Chart data={data.category}/></Panel>
      <Panel title="Urgency breakdown" detail="Counts active complaints by recorded priority or the explainable urgency rules."><Breakdown values={data.urgency}/></Panel>
      <Panel title="Complaints by region" detail="Counts complaints by region from the linked order or feedback."><Chart data={data.region}/></Panel>
      <Panel title="Complaints by carrier" detail="Counts complaints by carrier from the linked order or feedback."><Chart data={data.carrier}/></Panel>
      <Panel title="Customer ratings" detail="Counts imported feedback records by reported rating. Blank or invalid ratings are omitted."><Chart data={data.ratings}/></Panel>
      <Panel title="Data quality and sources" detail="Active import coverage and flags counted during validation. One record can have several flags.">
        <DataTable headers={['Source file', 'Type', 'Accepted rows', 'Flags']} rows={data.datasets.map(dataset => [
          dataset.filename, dataset.kind.replaceAll('_', ' '), dataset.count,
          Object.values(dataset.warnings).reduce<number>((total, value) =>
            total + (typeof value === 'number' ? value : Object.values(value).reduce((sum, count) => sum + count, 0)), 0)
        ])}/>
      </Panel>
    </div>
  </>}</Resource>
}

function Breakdown({ values }: { values: Point[] }) {
  const total = values.reduce((sum, item) => sum + item.count, 0)
  return <div className="breakdown">{values.map(item => <div key={item.name}><div><span>{item.name}</span><strong>{item.count}</strong></div>
    <div className="track"><div style={{ width: (total ? item.count / total * 100 : 0) + '%' }}/></div>
  </div>)}</div>
}

export function Analytics({ role, revision, filters, setFilters, onImport }: Filtered & { onImport?: () => void }) {
  const filterQuery = query(filters)
  const overview = useApi<Overview>('/overview' + (filterQuery ? '?' + filterQuery : ''), role, revision)
  const unfiltered = useApi<Overview>(filterQuery ? '/overview' : null, role, revision)
  const workspace = filterQuery ? unfiltered.data : overview.data
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState<{ answer: string; values: Point[]; dimension: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit() {
    setBusy(true); setAnswer(null); setError('')
    try { setAnswer(await api('/ask?' + query(filters), role, json({ question }))) }
    catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  if (workspace && !workspace.orders && !workspace.feedback) {
    return <Panel title="No data has been published"
      detail="Analytics, Orders, and Support all use the same Data Hub imports. A CSV analyzed in Test Your Data remains temporary until an admin confirms an import.">
      <div className="panel-body stack">
        <p>For orders and tickets in a single import, choose a feedback-with-orders CSV. Add order analytics for delivery outcomes and dispatch data for risk scoring when a model is configured.</p>
        {onImport && <div><button className="button primary" onClick={onImport}>Open Data Hub</button></div>}
      </div>
    </Panel>
  }
  return <>
    <FilterBar values={filters} set={value => { setAnswer(null); setFilters(value) }} options={overview.data?.options}/>
    <Panel title="Ask NovaCart" detail="Ask for complaint counts by date, region, carrier or status, or ask about late deliveries.">
      <div className="panel-body stack"><form className="form-row" onSubmit={e => { e.preventDefault(); void submit() }}>
        <label className="grow">Question<input value={question} maxLength={300} placeholder="How many complaints by carrier?" onChange={e => setQuestion(e.target.value)}/></label>
        <button className="button primary" disabled={!question.trim() || busy}>{busy ? 'Calculating…' : 'Ask NovaCart'}</button>
      </form>
      {error && <ErrorMessage message={error}/>}
      {answer && <><p role="status">{answer.answer}</p>{answer.dimension === 'total'
        ? <DataTable headers={['Metric', 'Count']} rows={answer.values.map(point => [point.name, point.count])}/>
        : <Chart data={answer.values} line={answer.dimension === 'date'}/>}</>}
      </div>
    </Panel>
    <Resource state={overview}>{data => <><div className="dashboard-grid">
      {([['date', 'Complaint trend'], ['region', 'By region'], ['carrier', 'By carrier'], ['category', 'By category'],
        ['status', 'By status'], ['urgency', 'By urgency'], ['ratings', 'Customer rating distribution']] as const).map(([key, title]) =>
        <Panel key={key} title={title}><Chart data={data[key]} line={key === 'date'}/></Panel>)}
      <Panel title="Repeat support contacts" detail="Counts complaints in this scope whose customer or order has another active complaint.">
        <div className="panel-body"><strong>{data.repeat_complaints}</strong> of {data.complaints} complaints</div>
      </Panel>
    </div>
    <ObservedDelivery data={data.delivery}/>
    <Panel title="Ratings and support tickets by observed delivery outcome"
      detail="Uses unique orders and feedback linked by order ID. Mean ratings use available ratings. Open tickets exclude resolved tickets.">
      <DataTable headers={['Observed outcome', 'Orders', 'Linked feedback', 'Rated feedback', 'Mean rating', 'Tickets', 'Open tickets']}
        rows={data.outcome_patterns.map(row => [row.name, row.orders, row.feedback, row.rated,
          row.average_rating ?? 'Unavailable', row.tickets, row.open_tickets])}/>
    </Panel>
    <Panel title="Extract changes" detail="Latest active extract per type. Comparisons cover the full source extracts.">
      <div className="panel-body stack">{data.extracts.length ? data.extracts.map(dataset => dataset.comparison &&
        <section className="stack" key={dataset.id}><h3><strong>{dataset.filename}</strong></h3>
          <Comparison value={dataset.comparison}/></section>) :
        <Empty title="No versioned extracts" detail="Use append, update or replace in the Data Hub to record comparisons."/>}</div>
    </Panel></>}</Resource>
  </>
}

export function Reports({ role, revision, filters, setFilters }: Filtered) {
  const overview = useApi<Overview>('/overview?' + query(filters), role, revision)
  return <>
    <FilterBar values={filters} set={setFilters} options={overview.data?.options}/>
    <Panel title="Download reports" detail="Export reports using the selected filters."><div className="panel-body button-row">
      <Download href={'/reports/pdf?' + query(filters)}>Download PDF</Download>
      <Download href={'/reports/complaints?' + query(filters)}>Complaint records</Download>
      <Download href={'/reports/analytics?' + query(filters)}>Analytics summary</Download>
    </div></Panel>
    <Panel title="Dataset and model limitations"><div className="panel-body">
      <Resource state={overview}>{result => <ul className="plain-list">{result.limitations.map(item => <li key={item}>{item}</li>)}</ul>}</Resource>
      <Resource state={useApi<{ model: string }>('/evaluation', role, revision)}>{result => <p>{result.model}</p>}</Resource>
    </div></Panel>
  </>
}

type EvaluationResult = {
  model: string; verified: number; evaluated: number;
  metrics: { category: string; precision: number; recall: number; f1: number; support: number }[] | null
  classes?: string[]; matrix?: number[][]; errors: { ticket_id: string; actual: string; predicted: string; text: string }[]
}

export function Evaluation({ role, revision, refresh, publicDemo }: Common & { refresh: () => void }) {
  const [source, setSource] = useState('Rules')
  const [target, setTarget] = useState('category')
  const result = useApi<EvaluationResult>('/evaluation?source=' + source + '&target=' + target, role, revision)
  const [file, setFile] = useState<File | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  async function upload() {
    if (!file) return
    setBusy(true); setError(''); setMessage('')
    try {
      const body = new FormData(); body.append('file', file)
      const data = await api<{ verified: number }>('/evaluation/labels', role, { method: 'POST', body })
      setMessage(data.verified + ' human-verified labels imported.'); refresh()
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <>
    <Panel title="Human review" detail="The sample spans category and urgency groups. Fill human_category, human_urgency (Low, Medium, High), or both. Mark human_verified as yes after review.">
      <div className="panel-body stack"><div><Download href="/evaluation/template">Export review sheet</Download></div>
        {role === 'admin' && !publicDemo && <div className="form-row"><label>Completed review CSV<input type="file" accept=".csv" onChange={e => setFile(e.target.files?.[0] ?? null)}/></label>
          <button className="button primary" disabled={!file || busy} onClick={upload}>{busy ? 'Importing…' : 'Import verified labels'}</button></div>}
        {error && <ErrorMessage message={error}/>}
        {message && <div className="notice" role="status">{message}</div>}
      </div>
    </Panel>
    <Panel title="Evaluation results"><div className="panel-body form-row">
      <label>Target<select value={target} onChange={e => setTarget(e.target.value)}>
        <option value="category">Complaint category</option><option value="urgency">Applied urgency</option></select></label>
      {target === 'category' && <label>Prediction source<select value={source} onChange={e => setSource(e.target.value)}>
        <option>Rules</option><option>Classifier</option></select></label>}
      </div>
      <Resource state={result}>{data => <>
        <div className="panel-body muted">{data.model} · {data.verified} verified · {data.evaluated} evaluated</div>
        {data.metrics ? <DataTable headers={['Category', 'Precision', 'Recall', 'F1', 'Support']} rows={data.metrics.map(row =>
          [row.category, row.precision.toFixed(3), row.recall.toFixed(3), row.f1.toFixed(3), row.support])}/>
          : <Empty title="Evaluation metrics unavailable" detail="Import human-verified labels for tickets with predictions from the selected source."/>}
      </>}</Resource>
    </Panel>
    <Resource state={result}>{data => data.metrics && <><Panel title="Confusion matrix" detail="Rows show verified labels. Columns show predictions.">
      <DataTable headers={['Verified label', ...(data.classes ?? [])]} rows={(data.matrix ?? []).map((row, i) => [data.classes?.[i], ...row])}/></Panel>
      <Panel title="Prediction errors"><DataTable headers={['Ticket', 'Verified', 'Predicted', 'Complaint']} rows={data.errors.map(row =>
        [row.ticket_id, row.actual, row.predicted, row.text])}/></Panel></>}</Resource>
  </>
}

type Order = { order_id: string; order_date?: string; region?: string; carrier?: string }
type Profile = { id: string; name?: string; orders: Order[]; feedback: Ticket[]; complaints: Ticket[]; activity: import('./api').Activity[] }

export function Customers({ role, revision, openTicket }: Common & { openTicket: (ident: string) => void }) {
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState('')
  const result = useApi<{ id: string; name?: string }[]>('/customers?' + query({ q: search }), role, revision)
  const profile = useApi<Profile>(selected ? '/customers/' + encodeURIComponent(selected) : null, role, revision)
  return <>
    <Panel title="Customer directory"><div className="panel-body"><label className="inline-field">Search customers<input type="search" placeholder="Customer ID or name" value={search} onChange={e => setSearch(e.target.value)}/></label></div>
      <Resource state={result}>{data => <DataTable headers={['Customer ID', 'Name']} rows={data.map(row =>
        [<button className="text-button" onClick={() => setSelected(row.id)}>{row.id}</button>, row.name || '—'])}/>}</Resource>
    </Panel>
    <Resource state={profile}>{row => <>
      <Panel title={row.name || 'Customer ' + row.id} detail={row.name ? row.id : undefined}><div className="panel-body">{row.orders.length} orders · {row.feedback.length} feedback records · {row.complaints.length} complaints</div></Panel>
      <Panel title="Linked orders"><DataTable headers={['Order', 'Date', 'Region', 'Carrier']} rows={row.orders.map(order =>
        [order.order_id, formatDate(order.order_date), order.region, order.carrier])}/></Panel>
      <Panel title="Feedback"><DataTable headers={['ID', 'Date', 'Feedback', 'Rating']} rows={row.feedback.map(item =>
        [item.id, formatDate(item.date), item.text, item.rating])}/></Panel>
      <Panel title="Complaint history"><DataTable headers={['Ticket', 'Category', 'Status']} rows={row.complaints.map(item =>
        [<button className="text-button" onClick={() => openTicket(item.id)}>{item.id}</button>, item.category, item.status])}/></Panel>
      <Panel title="Activity and response history"><Timeline entries={row.activity}/></Panel>
    </>}</Resource>
  </>
}

