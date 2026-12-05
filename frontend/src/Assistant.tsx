import { useState } from 'react'
import { api, json, type Role } from './api'
import { DataTable, ErrorMessage, Panel } from './components'

type Answer = {
  answer: string; method: string; model_status: string; publication: string | null; sources: string[]
  period: { start: string; end: string } | null
  metrics: { label: string; value: string | number }[]
  themes: { label: string; refs: string[]; suggested_action: string }[]
  evidence: { ref?: string; feedback_id?: string; order_id?: string; date?: string; source?: string;
    batch_id?: string; category?: string; carrier?: string; region?: string }[]
}

export function Assistant({ role, publicDemo }: { role: Role; publicDemo: boolean }) {
  const [question, setQuestion] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function ask() {
    if (!question.trim() || busy) return
    setBusy(true); setError(''); setAnswer(null)
    try {
      setAnswer(await api<Answer>('/assistant', role, json({ question, start: start || null, end: end || null })))
    } catch (err) {
      setError(err instanceof TypeError ? 'Could not reach the assistant. Check the connection and retry.' : (err as Error).message)
    } finally { setBusy(false) }
  }

  return <>
    <Panel title="Ask about published orders or feedback"
      detail={publicDemo ? 'Uses the shared synthetic demo. Test Your Data uploads stay in their temporary results.' :
        'Uses the records published through Data Hub. Test Your Data uploads stay in their temporary results.'}>
      <div className="panel-body stack">
        <form className="stack" onSubmit={event => { event.preventDefault(); void ask() }}>
          <label>Question<input value={question} maxLength={300}
            onChange={event => setQuestion(event.target.value)} placeholder="Which carrier has the most late deliveries?"/></label>
          <div className="form-row">
            <label>From<input type="date" value={start} onChange={event => setStart(event.target.value)}/></label>
            <label>To<input type="date" value={end} onChange={event => setEnd(event.target.value)}/></label>
            <button className="button primary" disabled={busy || !question.trim()}>{busy ? 'Checking published data…' : 'Ask NovaCart'}</button>
          </div>
        </form>
        <div className="button-row">{['How many orders were delivered late?', 'What are the top customer complaints?',
          'Show complaints about damaged items.', 'What should the support team prioritize?'].map(example =>
          <button type="button" className="button subtle" key={example} onClick={() => setQuestion(example)}>{example}</button>)}</div>
        {error && <ErrorMessage message={error}/>}
      </div>
    </Panel>
    {answer && <>
      <Panel title="Answer" detail={answer.method}>
        <div className="panel-body stack">
          <p role="status">{answer.answer}</p><p className="muted">{answer.model_status}</p>
          {answer.metrics.length > 0 && <DataTable headers={['Measure', 'Value']} rows={answer.metrics.map(row => [row.label, row.value])}/>}
          {answer.themes.map(theme => <p key={theme.label}><strong>{theme.label}</strong> ({theme.refs.join(', ')}) · {theme.suggested_action}</p>)}
        </div>
      </Panel>
      <Panel title="Evidence and data coverage">
        <div className="panel-body stack">
          <p>{answer.period ? 'Records in scope from ' + answer.period.start + ' to ' + answer.period.end : 'Record dates unavailable.'}</p>
          {answer.publication && <p className="muted">Publication {answer.publication}</p>}
          {answer.sources.length > 0 && <p>Active sources · {answer.sources.join(', ')}</p>}
        </div>
        <DataTable headers={['Ref', 'Feedback ID', 'Order ID', 'Date', 'Category', 'Carrier', 'Region', 'Source', 'Import batch']}
          rows={answer.evidence.map(row => [row.ref, row.feedback_id, row.order_id, row.date, row.category,
            row.carrier, row.region, row.source, row.batch_id])}/>
      </Panel>
    </>}
  </>
}
