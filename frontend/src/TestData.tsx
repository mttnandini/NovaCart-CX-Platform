import { useRef, useState, type FormEvent } from 'react'
import { Download, FileUp } from 'lucide-react'
import { api, type Delivery, type Point, type Role } from './api'
import { Chart, DataTable, ErrorMessage, Panel } from './components'
import { ObservedDelivery } from './SprintViews'

type Kind = 'feedback' | 'dispatch' | 'order_analytics'
type Report = {
  kind: Kind; received: number; valid: number; rejected: number; duplicates: number; scored: number; finding_count: number
  threshold: number; high_risk: number; observed: Delivery | null
  model_status: string; issues: string[]; chart: Point[]; csv: string
  preview: Record<string, string>[]
  results: Record<string, string | number | null>[]
}

const MAX_BYTES = 5_000_000
const resultColumns: Record<Kind, string[]> = {
  feedback: ['feedback_id', 'type', 'category', 'urgency', 'source', 'suggested_action', 'review'],
  dispatch: ['order_id', 'risk_probability', 'risk_level', 'source', 'model_version', 'suggested_action'],
  order_analytics: ['order_id', 'observed_outcome', 'carrier', 'region', 'dispatch_date', 'promised_date', 'delivered_date'],
}
const previewColumns: Record<Kind, string[]> = {
  feedback: ['feedback_id', 'text'],
  dispatch: ['order_id', 'dispatch_date', 'carrier', 'shipping_region'],
  order_analytics: ['order_id', 'dispatch_date', 'carrier', 'region'],
}
const instructions: Record<Kind, string> = {
  feedback: 'Use feedback_with_orders.csv or a CSV with feedback_id and text. Feedback dates and ratings are optional.',
  dispatch: 'For the Squad B demo, use orders_to_dispatch_example.csv with order_id, order_date, carrier, main_category, service_level, shipping_region, lane_load_ratio and is_first_order. Include dispatch_date for historical files. Local installations using the original model also require dispatch_date, order_amount, discount_amount, items and account_age_days.',
  order_analytics: 'Use orders_analysis.csv or a CSV with order_id and outcome_known plus was_late, or promised_date plus delivered_date. Carrier and shipping region are optional.',
}

const kindLabels = { feedback: 'Customer feedback', dispatch: 'Dispatch orders', order_analytics: 'Historical order analysis' }

export function TestData({ role, publicDemo, onImport }: { role: Role; publicDemo: boolean; onImport: (file?: File) => void }) {
  const [selection, setSelection] = useState<Kind | 'auto'>('auto')
  const [file, setFile] = useState<File | null>(null)
  const [analyzedFile, setAnalyzedFile] = useState<File | null>(null)
  const [result, setResult] = useState<Report | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [page, setPage] = useState(0)
  const [threshold, setThreshold] = useState('10')
  const input = useRef<HTMLInputElement>(null)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!file || busy) return
    setResult(null); setError(''); setPage(0)
    if (!/\.csv$/i.test(file.name) || file.size === 0 || file.size > MAX_BYTES) {
      setError('Choose a nonempty .csv file up to 5 MB.')
      return
    }
    setBusy(true)
    try {
      const report = await api<Report>('/test-data?kind=' + selection + '&threshold=' + Number(threshold || 10) / 100, role, {
        method: 'POST', headers: { 'Content-Type': 'text/csv' }, body: file,
        signal: AbortSignal.timeout(45_000),
      })
      setResult(report)
      if (!publicDemo) setAnalyzedFile(file)
      if (input.current) input.current.value = ''
      setFile(null)
    } catch (err) {
      if (err instanceof TypeError) {
        setError('Could not reach the CSV analysis service. Check your connection or that the local backend is running, then retry.')
      } else {
        setError(err instanceof Error && err.name !== 'TimeoutError' ? err.message : 'The CSV test timed out. Try a smaller file.')
      }
    } finally {
      setBusy(false)
    }
  }

  function download(report: Report) {
    const url = URL.createObjectURL(new Blob([report.csv], { type: 'text/csv;charset=utf-8;' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'novacart-' + report.kind + '-test-results.csv'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const kind = result?.kind ?? 'feedback'
  return <>
    <div className="notice">For demonstration purposes only. Upload synthetic or non-sensitive data. Uploaded files are processed temporarily and are not saved.</div>
    <Panel title="Analyze a CSV" detail="Use a UTF-8 CSV up to 5 MB and 15,000 records. Split larger files and keep the header in each part. These results stay on this page. The Admin and Support dashboards use Data Hub imports.">
      <form className="panel-body stack" onSubmit={submit}>
        <div className="form-row">
          <label>Dataset type<select value={selection} disabled={busy} onChange={e => {
            setSelection(e.target.value as Kind | 'auto'); setResult(null); setError('')
          }}>
            <option value="auto">Detect from CSV headers</option>
            <option value="feedback">Customer feedback</option><option value="dispatch">Dispatch orders</option>
            <option value="order_analytics">Historical order analysis</option>
          </select></label>
          <label className="grow">CSV file<input ref={input} type="file" accept=".csv,text/csv" disabled={busy}
            onChange={e => { setFile(e.target.files?.[0] ?? null); setAnalyzedFile(null); setResult(null); setError('') }}/></label>
          {selection === 'dispatch' && <label>High-risk cutoff (%)<input type="number" min={0} max={100} step="any" required
            value={threshold} disabled={busy} onChange={e => { setThreshold(e.target.value); setResult(null) }}/></label>}
          <button className="button primary" disabled={busy || !file}><FileUp size={16}/>{busy ? 'Analyzing…' : 'Analyze CSV'}</button>
        </div>
        <p className="muted">{selection === 'auto' ? 'Upload a feedback, dispatch or historical order CSV. NovaCart will choose the analysis from the headers.' : instructions[selection]}
          {selection === 'dispatch' && ' The default 10% cutoff is provisional.'}</p>
        {publicDemo ? <p className="muted">The public demo uses shared synthetic records. This upload stays in Test Your Data.</p> :
          <div className="button-row"><span>Want this file to feed shared dashboards?</span>
            <button className="button" type="button" disabled={busy}
              onClick={() => onImport(file ?? analyzedFile ?? undefined)}>
              {file || analyzedFile ? 'Review this CSV in Data Hub' : 'Open Data Hub'}
            </button></div>}
        {busy && <p role="status">Validating and analyzing the file…</p>}
        {error && <ErrorMessage message={error}/>}
      </form>
    </Panel>
    {result && <>
      <Panel title="Analysis summary" detail={result.model_status}>
        <div className="panel-body stack">
          <p><strong>{kindLabels[kind]}</strong></p>
          <p role="status">{result.received} received · {result.valid} valid · {result.rejected} rejected · {result.duplicates} duplicates
            {kind !== 'order_analytics' && ' · ' + result.scored + ' model-scored'}</p>
          {kind === 'dispatch' && result.scored > 0 && <p>{result.high_risk} of {result.scored} scored orders meet the {Number((result.threshold * 100).toFixed(2))}% cutoff.</p>}
          {result.issues.length > 0 && <div><strong>Validation findings</strong>
            <ul className="plain-list">{result.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>
            {result.finding_count > result.issues.length && <p>Showing {result.issues.length} of {result.finding_count} findings.</p>}
          </div>}
          <div className="button-row">
            <button className="button" disabled={!result.results.length} onClick={() => download(result)}><Download size={16}/>Download results CSV</button>
            <button className="button subtle" onClick={() => { setResult(null); setAnalyzedFile(null) }}>Clear results</button>
          </div>
        </div>
      </Panel>
      {result.observed ? <ObservedDelivery data={result.observed} filtered={false}/> : <Panel title={kind === 'feedback' ? 'Feedback categories' : 'Predicted delivery risk distribution'}>
        {result.chart.length ? <Chart data={result.chart}/> : <div className="panel-body"><p>No chart data is available.</p></div>}
      </Panel>}
      <Panel title="Input preview" detail="Up to eight valid records, with feedback text shortened for display.">
        <DataTable headers={previewColumns[kind].map(column => column.replaceAll('_', ' '))}
          rows={result.preview.map(row => previewColumns[kind].map(column => row[column]))}/>
      </Panel>
      <Panel title="Analysis results" detail={kind === 'feedback' ? 'Urgency and suggested actions are rule-based decision support.' :
        kind === 'dispatch' ? 'The risk score estimates late delivery. The model uses dispatch-time inputs.' :
          'Each row is one unique order with its observed outcome, when available.'}>
        <DataTable headers={resultColumns[kind].map(column => column.replaceAll('_', ' '))}
          rows={result.results.slice(page * 20, (page + 1) * 20).map(row => resultColumns[kind].map(column =>
            column === 'risk_probability' ? (typeof row[column] === 'number' ? (row[column] * 100).toFixed(1) + '%' : 'Not available') : row[column]))}/>
        {result.results.length > 20 && <div className="pagination">
          <span>Page {page + 1} of {Math.ceil(result.results.length / 20)}</span>
          <button className="button" disabled={!page} onClick={() => setPage(page - 1)}>Previous</button>
          <button className="button" disabled={(page + 1) * 20 >= result.results.length} onClick={() => setPage(page + 1)}>Next</button>
        </div>}
      </Panel>
    </>}
  </>
}
