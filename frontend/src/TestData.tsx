import { useRef, useState, type FormEvent } from 'react'
import { Download, FileUp } from 'lucide-react'
import { api, type Point, type Role } from './api'
import { Chart, DataTable, ErrorMessage, Panel } from './components'

type Kind = 'feedback' | 'dispatch'
type Report = {
  kind: Kind; received: number; analyzed: number; scored: number; skipped: number
  model_status: string; issues: string[]; chart: Point[]; csv: string
  preview: Record<string, string>[]
  results: Record<string, string | number | null>[]
}

const MAX_BYTES = 5_000_000
const feedbackColumns = ['feedback_id', 'category', 'urgency', 'source', 'suggested_action', 'review']
const dispatchColumns = ['order_id', 'risk_probability', 'source', 'model_version']

export function TestData({ role }: { role: Role }) {
  const [kind, setKind] = useState<Kind>('feedback')
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<Report | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [page, setPage] = useState(0)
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
      const report = await api<Report>('/test-data?kind=' + kind, role, {
        method: 'POST', headers: { 'Content-Type': 'text/csv' }, body: file,
        signal: AbortSignal.timeout(45_000),
      })
      setResult(report)
    } catch (err) {
      setError(err instanceof Error && err.name !== 'TimeoutError' ? err.message : 'The CSV test timed out. Try a smaller file.')
    } finally {
      if (input.current) input.current.value = ''
      setFile(null); setBusy(false)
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

  const resultColumns = kind === 'feedback' ? feedbackColumns : dispatchColumns
  const previewColumns = kind === 'feedback' ? ['feedback_id', 'text'] : ['order_id', 'dispatch_date', 'carrier', 'shipping_region']
  return <>
    <div className="notice">For demonstration purposes only. Upload synthetic or non-sensitive data. Uploaded files are processed temporarily and are not saved.</div>
    <Panel title="Analyze a CSV" detail="Use a comma-separated UTF-8 file up to 5 MB and 15,000 records. Split larger extracts into separate files. Testing does not create orders, tickets or import batches.">
      <form className="panel-body stack" onSubmit={submit}>
        <div className="form-row">
          <label>Dataset type<select value={kind} disabled={busy} onChange={e => {
            setKind(e.target.value as Kind); setResult(null); setError('')
          }}>
            <option value="feedback">Customer feedback</option><option value="dispatch">Dispatch orders</option>
          </select></label>
          <label className="grow">CSV file<input ref={input} type="file" accept=".csv,text/csv" disabled={busy}
            onChange={e => { setFile(e.target.files?.[0] ?? null); setResult(null); setError('') }}/></label>
          <button className="button primary" disabled={busy || !file}><FileUp size={16}/>{busy ? 'Analyzing…' : 'Analyze CSV'}</button>
        </div>
        <p className="muted">{kind === 'feedback' ? 'Required columns: feedback_id and text.' :
          'Required columns: order_id, order_date, dispatch_date, order_amount, discount_amount, items, is_first_order, account_age_days, lane_load_ratio, main_category, carrier, service_level, shipping_region.'}</p>
        {busy && <p role="status">Validating and analyzing the file…</p>}
        {error && <ErrorMessage message={error}/>}
      </form>
    </Panel>
    {result && <>
      <Panel title="Analysis summary" detail={result.model_status}>
        <div className="panel-body stack">
          <p role="status">{result.received} received · {result.analyzed} analyzed · {result.scored} model-scored · {result.skipped} skipped</p>
          {result.issues.length > 0 && <div><strong>Validation findings</strong>
            <ul className="plain-list">{result.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>
            {result.skipped > result.issues.length && <p>Showing the first {result.issues.length} issues.</p>}
          </div>}
          <div className="button-row">
            <button className="button" disabled={!result.results.length} onClick={() => download(result)}><Download size={16}/>Download results CSV</button>
            <button className="button subtle" onClick={() => setResult(null)}>Clear results</button>
          </div>
        </div>
      </Panel>
      <Panel title={kind === 'feedback' ? 'Complaint categories' : 'Predicted delivery risk distribution'}>
        {result.chart.length ? <Chart data={result.chart}/> : <div className="panel-body"><p>No chart data is available.</p></div>}
      </Panel>
      <Panel title="Input preview" detail="Up to eight valid records, with feedback text shortened for display.">
        <DataTable headers={previewColumns.map(column => column.replaceAll('_', ' '))}
          rows={result.preview.map(row => previewColumns.map(column => row[column]))}/>
      </Panel>
      <Panel title="Analysis results" detail={kind === 'feedback' ? 'Urgency and suggested actions use support rules.' :
        'Risk is a model estimate for late delivery. Observed outcomes are excluded from the model inputs.'}>
        <DataTable headers={resultColumns.map(column => column.replaceAll('_', ' '))}
          rows={result.results.slice(page * 20, (page + 1) * 20).map(row => resultColumns.map(column =>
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
