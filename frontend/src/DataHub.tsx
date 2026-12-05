import { useRef, useState } from 'react'
import { Database, Upload } from 'lucide-react'
import { api, formatDate, setWorkspaceToken, useApi } from './api'
import type { Dataset, ExtractComparison, Role } from './api'
import { DataTable, ErrorMessage, Panel, Resource } from './components'
import { Comparison } from './SprintViews'

const types: Record<string, string> = {
  auto: 'Detect from columns', feedback: 'Customer feedback', order_analytics: 'Order analytics',
  dispatch: 'Orders at dispatch', joined: 'Feedback with orders', orders: 'Orders',
}

type Sample = Record<string, string | number | boolean>
type Preview = {
  kind: string; detected_kind: string; columns: string[]; mapping: Record<string, string>; total: number
  ready: number; errors: string[]; duplicate_import: boolean; warnings: Dataset['warnings']
  unmapped: string[]; sample: Sample[]; comparison?: ExtractComparison
  can_record?: boolean; impact?: { added: number; matching_applied: number; skipped: number }
}
type Entry = {
  id: string; file: File; kind: string; mode: 'append' | 'update' | 'replace'; source_date: string
  mapping: Record<string, string>; preview?: Preview; error?: string; dirty?: boolean
}

function entryFor(file: File, mode: Entry['mode'] = 'update'): Entry {
  return { id: crypto.randomUUID(), file, kind: 'auto', mapping: {}, mode, source_date: '',
    error: !/\.csv$/i.test(file.name) || !file.size ? 'Choose a nonempty .csv file.' : undefined }
}

function SampleTable({ sample }: { sample: Sample[] }) {
  const headers = Array.from(new Set(sample.flatMap(Object.keys)))
  return <DataTable headers={headers.map(label => label.replaceAll('_', ' '))}
    rows={sample.map(row => headers.map(key => row[key] === undefined ? null : String(row[key])))}/>
}

function Warnings({ warnings }: { warnings: Dataset['warnings'] }) {
  return <DataTable headers={['Validation check', 'Result']} rows={Object.entries(warnings).map(([key, value]) =>
    [key.replaceAll('_', ' '), typeof value === 'number' ? value :
      Object.entries(value).map(([field, count]) => field + ' (' + count + ')').join(', ') || 'None'])}/>
}

export function DataHub({ role, revision, refresh, onImported, publicDemo, onTest, stagedFile }: {
  role: Role; revision: number; refresh: () => void; onImported: (message: string) => void
  publicDemo: boolean; onTest: () => void; stagedFile?: File
}) {
  const input = useRef<HTMLInputElement>(null)
  const [entries, setEntries] = useState<Entry[]>(() => stagedFile && role === 'admin' && !publicDemo ? [entryFor(stagedFile)] : [])
  const [selected, setSelected] = useState('')
  const [replacement, setReplacement] = useState<Dataset | null>(null)
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const history = useApi<Dataset[]>('/imports', role, revision)
  const detail = useApi<{ sample: Sample[]; feedback: number; orders: number; mapping: Record<string, string> }>(
    selected ? '/datasets/' + selected : null, role, revision)
  const ready = entries.length > 0 && entries.every(entry => entry.preview?.can_record && !entry.preview.errors.length &&
    !entry.preview.duplicate_import && !entry.error && !entry.dirty)

  function add(files: FileList | File[]) {
    if (pending || !files.length) return
    setError(''); setMessage('')
    if ((replacement ? 0 : entries.length) + files.length > (replacement ? 1 : 20)) {
      setError(replacement ? 'Choose one CSV for replacement.' : 'Choose up to 20 files per batch.')
      return
    }
    const incoming = Array.from(files, file => entryFor(file, replacement ? 'replace' : 'update'))
    setEntries(current => replacement ? incoming : [...current, ...incoming])
  }

  function edit(id: string, changes: Partial<Entry>) {
    setEntries(current => current.map(entry => entry.id === id ? { ...entry, ...changes } : entry))
  }

  async function process(mode: 'preview' | 'confirm', targets: Entry[]) {
    if (pending || !targets.length) return
    if (mode === 'confirm' && (!ready || (replacement &&
      !window.confirm('Replace this dataset? Active records and analytics may change. Ticket statuses, assignments and response history are retained.')))) return
    setPending(mode === 'preview' ? 'Uploading and validating CSV files…' : 'Importing and indexing. Publication is in progress…')
    setError(''); setMessage('')
    const body = new FormData()
    targets.forEach(entry => body.append('files', entry.file))
    body.append('manifest', JSON.stringify({
      items: targets.map(({ kind, mapping, mode, source_date }) => ({ kind, mapping, mode, source_date: source_date || null })),
      replace: replacement?.id, confirmed_replace: mode === 'confirm' && Boolean(replacement),
    }))
    try {
      if (mode === 'preview') {
        const result = await api<{ files: (Preview | { error: string })[] }>('/datasets/batch/preview', role,
          { method: 'POST', body, signal: AbortSignal.timeout(120_000) })
        result.files.forEach((preview, index) => edit(targets[index].id, 'error' in preview
          ? { error: preview.error, preview: undefined, dirty: true }
          : { preview, error: '', dirty: false }))
      } else {
        const result = await api<{ imported: number; files: number[] }>('/datasets/batch/confirm', role, { method: 'POST', body })
        setEntries([]); setReplacement(null)
        onImported('Published ' + result.imported + ' source records across ' + result.files.length + ' files. Search index updated.')
      }
    } catch (err) {
      if (mode === 'preview') targets.forEach(entry => edit(entry.id, { dirty: true }))
      setError((err instanceof Error && err.name === 'TimeoutError') ? 'Validation timed out. Try a smaller batch.'
        : err instanceof TypeError ? 'The local API could not be reached. Check that the backend is running.'
        : err instanceof Error ? err.message : 'The dataset request failed.')
    } finally { setPending('') }
  }

  async function remove(dataset: Dataset) {
    if (pending || !window.confirm('Delete ' + dataset.filename + ' from active data? Its exclusive records will leave analytics. Ticket actions, response history and the import log will be retained.')) return
    setPending('Deleting dataset…'); setError(''); setMessage('')
    try {
      await api('/datasets/' + dataset.id + '?confirmed=true', role, { method: 'DELETE' })
      setMessage(dataset.filename + ' removed from active datasets.')
      refresh()
    } catch (err) { setError(err instanceof Error ? err.message : 'Dataset deletion failed.') }
    finally { setPending('') }
  }

  return <>
    <Panel title={replacement ? 'Replace ' + replacement.filename : 'Upload datasets'}
      detail={replacement ? 'The replacement updates source records and analytics. Ticket activity and response history are retained.'
        : 'Confirm a batch here once. Overview, Operations, and Insights read the same imported records.'}>
      <div className="panel-body stack">
        {publicDemo ? <div className="button-row">
          <p>This public workspace is read-only and already contains synthetic demo data.</p>
          <button className="button primary" onClick={onTest}>Test Your Data</button>
        </div> : role === 'admin' ? <>
          {stagedFile && entries.some(entry => entry.file === stagedFile) && <div className="notice">
            {stagedFile.name} is ready for review. Validate the file, then confirm the import to publish it to the shared workspace.
          </div>}
          <details><summary>Administrator access</summary>
            <label className="inline-field">Workspace token, if configured<input type="password" autoComplete="off"
              onChange={e => setWorkspaceToken(e.target.value)} /></label>
            <p className="muted">The token stays in memory until this browser page reloads.</p>
          </details>
          <input ref={input} hidden type="file" accept=".csv,text/csv" multiple={!replacement} aria-label="CSV files"
            onChange={e => { if (e.currentTarget.files) add(e.currentTarget.files); e.currentTarget.value = '' }}/>
          <div className="data-notice" onDragOver={e => e.preventDefault()} onDrop={e => {
            e.preventDefault(); add(e.dataTransfer.files)
          }}><span className="empty-icon"><Upload size={18}/></span>
            <div><strong>{replacement ? 'Drop a replacement CSV' : 'Drop CSV files here'}</strong>
              <p>For the broadest coverage with one file, choose a feedback-with-orders CSV. Select up to 20 complementary files in one batch.</p></div>
            <button className="button" disabled={!!pending} onClick={() => input.current?.click()}>{replacement ? 'Choose CSV' : 'Choose CSV files'}</button>
          </div>
          <div className="button-row">
            <button className="button" disabled={!entries.length || !!pending} onClick={() => process('preview', entries)}>Validate all files</button>
            <button className="button primary" disabled={!ready || !!pending} onClick={() => process('confirm', entries)}>
              {replacement ? 'Confirm replacement' : 'Confirm import and view Overview'}
            </button>
            {replacement && <button className="button subtle" disabled={!!pending} onClick={() => { setReplacement(null); setEntries([]) }}>Cancel replacement</button>}
          </div>
        </> : <p>Switch to the Admin workspace to manage dataset sources.</p>}
        {pending && <div className="notice" role="status">{pending}</div>}
        {error && <ErrorMessage message={'Failed · ' + error}/>}
        {message && <div className="notice" role="status">{message}</div>}
      </div>
    </Panel>
    {!publicDemo && role === 'admin' && entries.map(entry => {
      const preview = entry.preview
      return <Panel key={entry.id} title={entry.file.name} detail={preview ?
        preview.ready + ' of ' + preview.total + ' rows ready · Detected ' + types[preview.detected_kind] : 'Awaiting validation'}>
        <div className="panel-body stack">
          <div className="form-row">
            <label>Dataset type<select value={entry.kind} disabled={!!pending} onChange={e =>
              edit(entry.id, { kind: e.target.value, mapping: {}, preview: undefined, dirty: true })}>
              {Object.entries(types).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <label>Import mode<select value={entry.mode} disabled={!!pending || !!replacement} onChange={e =>
              edit(entry.id, { mode: e.target.value as Entry['mode'], dirty: true })}>
              {replacement ? <option value="replace">Replace selected source</option> : <>
                <option value="update">Update matching IDs and add new</option>
                <option value="append">Append new IDs only</option>
              </>}
            </select></label>
            <label>Source date<input type="date" value={entry.source_date} disabled={!!pending} onChange={e =>
              edit(entry.id, { source_date: e.target.value })}/></label>
            <button className="button" disabled={!!pending} onClick={() => process('preview', [entry])}>Validate preview</button>
            <button className="button subtle" disabled={!!pending} onClick={() => setEntries(current => current.filter(item => item.id !== entry.id))}>Remove file</button>
          </div>
          {entry.error && <ErrorMessage message={entry.error}/>}
          {entry.dirty && preview && <div className="notice">Validate again before confirming this file.</div>}
          {preview && <>
            {preview.duplicate_import && <ErrorMessage message="This dataset duplicates an imported file or a file in this batch."/>}
            {preview.errors.map(issue => <ErrorMessage key={issue} message={issue}/>)}
            {!preview.can_record && !preview.errors.length && <ErrorMessage message="The extract has no valid IDs."/>}
            {preview.impact && <p>{preview.impact.added} new active IDs, {preview.impact.matching_applied} matching IDs applied,
              {' '}{preview.impact.skipped} skipped by import mode. {preview.ready === 0 && preview.can_record &&
                'Confirm to record the extract without applying rows.'}</p>}
            {preview.comparison && <Comparison value={preview.comparison}/>}
            <div className="map-grid">{Object.entries(preview.mapping).map(([field, source]) => <label key={field}>
              {field.replaceAll('_', ' ')}<select value={entry.mapping[field] ?? source} disabled={!!pending}
                onChange={e => edit(entry.id, { mapping: { ...entry.mapping, [field]: e.target.value }, dirty: true })}>
                <option value="">Unmapped</option>{preview.columns.map(column => <option key={column}>{column}</option>)}
              </select></label>)}</div>
            {preview.unmapped.length > 0 && <p className="muted">Unmapped columns · {preview.unmapped.join(', ')}</p>}
            <Warnings warnings={preview.warnings}/>
            <SampleTable sample={preview.sample}/>
          </>}
        </div>
      </Panel>
    })}
    <Panel title="Dataset inventory" detail="Active datasets contribute to shared views. Legacy imports are retained with their original records.">
      <Resource state={history}>{rows => <DataTable headers={['Dataset', 'Type', 'Rows', 'Imported', 'Status', 'Actions']}
        rows={rows.filter(row => ['Active', 'Legacy'].includes(row.status)).map(row => [
          row.filename, types[row.kind] ?? row.kind, row.count, formatDate(row.created), row.status,
          <div className="button-row"><button className="button" onClick={() => setSelected(row.id)}>Preview</button>
            {row.status === 'Active' && role === 'admin' && !publicDemo && <>
              <button className="button" disabled={!!pending} onClick={() => { setReplacement(row); setEntries([]); setError(''); setMessage(''); window.scrollTo(0, 0) }}>Replace</button>
              <button className="button" disabled={!!pending} onClick={() => remove(row)}>Delete</button>
            </>}</div>,
        ])}/>}</Resource>
    </Panel>
    {selected && <Panel title="Dataset preview"><div className="panel-body stack">
      <div><button className="button" onClick={() => setSelected('')}>Close preview</button></div>
      <Resource state={detail}>{data => Object.keys(data.mapping).length ? <>
        <p>{data.feedback} feedback records · {data.orders} unique source orders</p><SampleTable sample={data.sample}/>
      </> : <div className="notice"><Database size={17}/>Row-level source provenance is unavailable for this legacy import.</div>}</Resource>
    </div></Panel>}
    <Panel title="Import history"><Resource state={history}>{rows => <DataTable
      headers={['Dataset', 'Type', 'Applied rows', 'Source date', 'Batch ID', 'Mode', 'Imported', 'Status']}
      rows={rows.map(row => [row.filename, types[row.kind] ?? row.kind, row.count, row.source_date, row.batch_id,
        row.mode, formatDate(row.created), row.status])}/>}</Resource></Panel>
  </>
}
