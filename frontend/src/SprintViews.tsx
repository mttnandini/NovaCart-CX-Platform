import { useState } from 'react'
import { api, useApi } from './api'
import type { Delivery, ExtractComparison, Point, RiskPrediction, Role } from './api'
import { Chart, DataTable, ErrorMessage, Panel, Resource } from './components'

const metrics: Record<string, string> = {
  records: 'Stable IDs', complaints: 'Complaint IDs', unique_orders: 'Unique orders',
  known_outcomes: 'Known delivery outcomes', late_rate: 'Late rate (%)', average_rating: 'Mean available rating',
}

export function Comparison({ value }: { value: ExtractComparison }) {
  return <>
    <p>Previous source · {value.previous_name || 'None available'}</p>
    <p>{value.added} new IDs · {value.changed} changed · {value.duplicates} identical · {value.absent} absent from incoming file</p>
    <DataTable headers={['Metric', 'Previous', 'Incoming', 'Change']} rows={value.metrics
      .filter(row => row.current !== null || row.previous !== null)
      .map(row => [metrics[row.key] ?? row.key, row.previous, row.current,
        row.delta === null ? '—' : (row.delta > 0 ? '+' : '') + row.delta + (row.key === 'late_rate' ? ' pp' : '')])}/>
    <p className="muted">Each extract counts stable IDs once. Late rate divides late orders by known outcomes.
      Mean rating uses available feedback ratings.</p>
  </>
}

export function ObservedDelivery({ data, filtered = true }: { data: Delivery; filtered?: boolean }) {
  return <>
    <Panel title="Observed delivery outcomes" detail={'Unique orders. Late rates exclude unknown outcomes.' +
      (filtered ? ' Date filters use dispatch date when available and order date otherwise.' : '')}>
      <div className="panel-body"><strong>{data.late_rate === null ? 'Late rate unavailable' : data.late_rate + '% late'}</strong>
        <p>{data.known} known outcomes · {data.unknown} unknown</p></div>
      <Chart data={[{ name: 'Late', count: data.late }, { name: 'On time', count: data.on_time }, { name: 'Unknown', count: data.unknown }]}/>
    </Panel>
    {(['carrier', 'region'] as const).map(key => <Panel key={key} title={'Observed performance by ' + key}
      detail={'Rates are descriptive. Compare known and unknown coverage before comparing performance.' +
        (!filtered && data[key].length > 20 ? ' The 20 largest groups are shown.' : '')}>
      <DataTable headers={[key, 'Late', 'On time', 'Unknown', 'Late rate']} rows={(filtered ? data[key] :
        [...data[key]].sort((a, b) => (b.known + b.unknown) - (a.known + a.unknown)).slice(0, 20)).map(row =>
        [row.name, row.late, row.on_time, row.unknown, row.late_rate === null ? '—' : row.late_rate + '%'])}/>
    </Panel>)}
  </>
}

type RiskGroup = { name: string; scored: number; high_risk: number; mean_risk: number }
type RiskResult = {
  status: string; linked: number; supplied: number; supplied_linked: number; model_version: string | null
  total_dispatched: number; high_risk: number; threshold: number; distribution: Point[]
  rows: RiskPrediction[]; carrier: RiskGroup[]; region: RiskGroup[]
  evaluation: { test_from: string; training: number; tested: number; auc: number | null; false_alarms: number | null;
    missed_late: number | null; actual_late: number; source_orders: number; invalid_features: number } | null
}

const percentage = (value: number) => (value * 100).toFixed(1) + '%'

export function DeliveryRisk({ role, revision, refresh, publicDemo }: { role: Role; revision: number; refresh: () => void; publicDemo?: boolean }) {
  const [cohort, setCohort] = useState('all')
  const [thresholdInput, setThresholdInput] = useState('10')
  const [threshold, setThreshold] = useState(10)
  const result = useApi<RiskResult>('/delivery-risk?cohort=' + cohort + '&threshold=' + threshold / 100, role, revision)
  const [file, setFile] = useState<File | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function upload() {
    if (!file || busy) return
    setBusy(true); setError(''); setStatus('')
    try {
      const body = new FormData()
      body.append('file', file)
      const response = await api<{ imported: number }>('/delivery-risk', role, { method: 'POST', body })
      setStatus(response.imported + ' predictions accepted.'); refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not validate predictions.')
    } finally { setBusy(false) }
  }
  return <>
    <Panel title="Risk settings" detail="10% is a proposed threshold for investigation. It has not been validated as a business policy.">
      <form className="panel-body form-row" onSubmit={e => { e.preventDefault(); setThreshold(Number(thresholdInput)) }}>
        <label>Prediction source<select value={cohort} onChange={e => setCohort(e.target.value)}>
          <option value="all">All sources</option><option value="historical">Historical holdout</option>
          <option value="new">New dispatch</option><option value="supplied">Supplied predictions</option>
        </select></label>
        <label>High-risk threshold (%)<input type="number" value={thresholdInput} required min={0} max={100} step="any"
          onChange={e => setThresholdInput(e.target.value)}/></label>
        <button className="button" type="submit">Apply threshold</button>
      </form>
    </Panel>
    <Resource state={result}>{data => <>
      <Panel title={data.status} detail="Coverage uses unique active order IDs. Historical holdout scores are retrospective. New dispatch scores use dispatch-time fields.">
        <div className="panel-body"><DataTable headers={['Dispatched orders', 'Orders with predictions', 'High risk at ' + percentage(data.threshold)]}
          rows={[[data.total_dispatched, data.linked, data.high_risk]]}/></div>
        <div className="panel-body"><p>{data.supplied_linked} of {data.supplied} supplied predictions linked.
          {' '}{data.model_version ? 'Delivery model ' + data.model_version : 'Delivery model not configured.'}
          {data.model_version && data.linked === 0 && ' Import matching dispatch orders in Data Hub to view order-level scores.'}</p></div>
      </Panel>
      <Panel title="Held-out model evaluation" detail="Uses known outcomes from the chronological test period. The results describe this sample and do not establish production readiness.">
        {data.evaluation ? <div className="panel-body stack">
          <p>Test period starts {data.evaluation.test_from}. Trained on {data.evaluation.training} orders and evaluated on {data.evaluation.tested} orders
            {' '}({data.evaluation.actual_late} late). {data.evaluation.invalid_features} of {data.evaluation.source_orders} source rows had invalid features.</p>
          <DataTable headers={['ROC AUC', 'False alarms', 'Late orders missed']} rows={[[data.evaluation.auc?.toFixed(3) ?? 'Unavailable',
            data.evaluation.false_alarms ?? 'Unavailable', data.evaluation.missed_late ?? 'Unavailable']]}/>
          <p>False alarms are flagged on-time orders. Misses are late orders below {percentage(data.threshold)}.
            {data.evaluation.auc === null && ' AUC requires both outcome classes in the test period.'}</p>
        </div> : <div className="panel-body"><p>Not configured</p></div>}
      </Panel>
      <Panel title="Risk distribution" detail="Counts of scored orders by predicted late risk.">
        <Chart data={data.distribution}/>
      </Panel>
      {(['carrier', 'region'] as const).map(dimension => <Panel key={dimension}
        title={'Risk by ' + (dimension === 'region' ? 'shipping region' : 'carrier')}>
        <DataTable headers={['Group', 'Scored orders', 'High-risk orders', 'Mean predicted risk']}
          rows={data[dimension].map(row => [row.name, row.scored, row.high_risk, percentage(row.mean_risk)])}/>
      </Panel>)}
      <Panel title="Order predictions" detail="Showing up to 100 orders by predicted risk. When viewing all sources, a supplied prediction takes precedence for the same order.">
        <DataTable headers={['Order ID', 'Predicted late risk', 'Source', 'Actual outcome', 'Carrier', 'Shipping region', 'Model', 'Predicted at', 'Suggested investigation']}
          rows={data.rows.map(row => [row.order_id, percentage(row.probability) + (row.high_risk ? ' · High' : ''), row.source,
            row.actual, row.carrier, row.region, row.model_version, row.predicted_at ? new Date(row.predicted_at).toLocaleString() : null,
            row.investigation])}/>
      </Panel>
    </>}</Resource>
    {role === 'admin' && !publicDemo && <Panel title="Import model predictions" detail="Supply the delivery team’s dispatch-time predictions.">
      <div className="panel-body stack">
        <p>CSV columns: order_id, risk_probability, model_version, predicted_at, feature_columns.
          Separate feature names with a pipe and include a time-zone offset on each prediction timestamp.</p>
        <div className="form-row">
          <label>Prediction CSV<input type="file" accept=".csv,text/csv" disabled={busy} onChange={e => setFile(e.target.files?.[0] ?? null)}/></label>
          <button className="button primary" disabled={!file || busy} onClick={upload}>{busy ? 'Validating…' : 'Validate and import predictions'}</button>
        </div>
        {error && <ErrorMessage message={error}/>}
        {status && <div className="notice" role="status">{status}</div>}
      </div>
    </Panel>}
  </>
}
