import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Bell, ChartNoAxesCombined, CircleGauge, Database, FileBarChart, FileUp, House, Menu, Package, ScanSearch, Search, Send, Ticket, Users } from 'lucide-react'
import { Analytics, Customers, Dashboard, Evaluation, Reports } from './DataViews'
import { DataHub } from './DataHub'
import { Assistant } from './Assistant'
import { Orders } from './Orders'
import { OrderTracking } from './OrderTracking'
import { DeliveryRisk } from './SprintViews'
import { TestData } from './TestData'
import { Queue, TicketDrawer } from './TicketViews'
import { Walkthrough } from './Walkthrough'
import { WorkspaceEntry } from './SignIn'
import { api, useApi } from './api'
import type { Filters, Role } from './api'
import './style.css'

const navigation = [
  { group: 'Workspace', items: [
    { id: 'welcome', title: 'Welcome', icon: House, description: 'Choose a workspace to get started.' },
    { id: 'overview', title: 'Overview', icon: CircleGauge, description: 'Track customer feedback and the complaint queue.' },
    { id: 'imports', title: 'Data Hub', icon: Database, description: 'Validate, import and manage the datasets used across NovaCart.' },
    { id: 'test-data', title: 'Test Your Data', icon: FileUp, description: 'Analyze a sample CSV in a temporary workspace.' },
  ] },
  { group: 'Operations', items: [
    { id: 'orders', title: 'Orders', icon: Package, description: 'Track imported orders, delivery risk, and internal alerts.' },
    { id: 'order-tracking', title: 'Order Tracking', icon: Search, description: 'Tracking from imported data' },
    { id: 'tickets', title: 'Tickets', icon: Ticket, description: 'Search, assign and update complaint tickets.' },
    { id: 'urgent', title: 'Urgent response', icon: Bell, description: 'Review unresolved complaints flagged as high priority.' },
    { id: 'responses', title: 'Response drafts', icon: Send, description: 'Select up to five tickets, edit drafts and simulate approved responses.' },
    { id: 'customers', title: 'Customer 360', icon: Users, description: 'Explore linked orders, feedback and support activity.' },
  ] },
  { group: 'Insights', items: [
    { id: 'assistant', title: 'Ask NovaCart AI', icon: ScanSearch, description: 'Ask about published orders and customer feedback.' },
    { id: 'analytics', title: 'Analytics', icon: ChartNoAxesCombined, description: 'Explore complaint trends and ask questions about imported records.' },
    { id: 'delivery-risk', title: 'Delivery risk', icon: ScanSearch, description: 'Review dispatch-time risk, held-out evaluation and observed outcomes.' },
    { id: 'intelligence', title: 'Complaint intelligence', icon: ScanSearch, description: 'Review classifications, urgency signals and recommended actions.' },
    { id: 'evaluation', title: 'Model evaluation', icon: Activity, description: 'Compare predictions against human-verified labels.' },
    { id: 'reports', title: 'Reports', icon: FileBarChart, description: 'Download filtered complaint records and analytics summaries.' },
  ] },
] as const

type Page = typeof navigation[number]['items'][number]['id']
const entries = navigation.flatMap(group => [...group.items])
const tourSteps = {
  'order-tracking': [
    'Search by order ID to see the latest published status, known shipment milestones, and linked complaints.',
  ],
  assistant: [
    'Ask about observed late deliveries, complaint categories or support priorities.',
    'Review the calculations, evidence IDs and publication shown with the answer.',
  ],
  imports: [
    'Switch to Admin in the top bar, then choose feedback, order or dispatch CSVs.',
    'Validate the preview, check matching IDs and metric changes, then confirm Append, Update or Replace.',
    'Check Dataset inventory and Import history for sources, dates and batches.',
  ],
  'test-data': [
    'Choose feedback, dispatch orders or historical order analysis and upload a synthetic or non-sensitive CSV.',
    'Review validation findings and download the analysis without importing records.',
  ],
  overview: [
    'Check feedback volume, open urgent issues and average rating.',
    'Scan category, carrier and rating charts for patterns worth investigating.',
  ],
  urgent: [
    'Open an unresolved high-priority ticket to see its urgency reason and suggested action.',
    'Check for a repeat complaint and verify the customer and order context before acting.',
  ],
  orders: [
    'Filter imported orders by lifecycle stage, risk, carrier or destination.',
    'Open an order to see its prediction, model version, timestamp and any warehouse cutoff result.',
    'Review internal alerts and prepare a customer update draft when needed.',
  ],
  tickets: [
    'Search or filter by status, priority, category or date, then select a ticket ID.',
    'In Ticket operations, assign an agent, add a review note and update the status.',
    'Use Show archived tickets to find complaints removed from active sources.',
  ],
  customers: [
    'Search by customer name or ID and select a customer.',
    'Compare linked orders, feedback and support activity before responding.',
  ],
  intelligence: [
    'Turn on Needs review to find uncertain classifications.',
    'Select tickets and choose Process selected. Open a ticket to see its classification source, priority reason and recommendation.',
  ],
  responses: [
    'Select up to five tickets and choose Generate drafts.',
    'Review and edit the text. An admin can approve and simulate sending, which adds an activity record.',
  ],
  analytics: [
    'Use the filters to examine complaint trends, observed delivery outcomes, ratings and support tickets.',
    'Compare carrier, region and extract changes. Use Ask NovaCart for supported questions about the imported records.',
  ],
  'delivery-risk': [
    'Choose historical holdout, new dispatch or supplied predictions and set an investigation threshold.',
    'Compare predicted risk with observed outcomes. Use the held-out evaluation to see false alarms and missed late orders.',
    'An admin can import dispatch orders in Data Hub or upload supplied predictions on this page.',
  ],
  evaluation: [
    'Export the review sheet, add verified category and urgency labels, and reimport it as an admin.',
    'Choose a target and source to review precision, recall, F1, the confusion matrix and errors when available.',
  ],
  reports: [
    'Set the filters for the period or groups you want to report on.',
    'Download a PDF with charts, coverage and limitations, or export the complaint and analytics CSVs.',
  ],
} satisfies Record<Exclude<Page, 'welcome'>, readonly string[]>
const chapters = entries.flatMap(entry => entry.id === 'welcome' ? [] : [{ ...entry, steps: tourSteps[entry.id] }])
function readPage(): Page {
  const hash = window.location.hash.slice(1)
  return entries.find(entry => entry.id === hash)?.id ?? 'welcome'
}

function App({ publicDemo, accountEmail, signOut }: { publicDemo: boolean; accountEmail?: string; signOut?: () => void }) {
  const [page, setPage] = useState<Page>(readPage)
  const [role, setRole] = useState<Role>(() => localStorage.getItem('novacart-role') === 'agent' ? 'agent' : 'admin')
  const [revision, setRevision] = useState(0)
  const [ticket, setTicket] = useState('')
  const [filters, setFilters] = useState<Filters>({})
  const [importMessage, setImportMessage] = useState('')
  const [stagedFile, setStagedFile] = useState<File>()
  const [sidebar, setSidebar] = useState(false)
  const lastPublication = useRef<string | null>(null)
  const [coverage, setCoverage] = useState<{ orders: number; feedback: number; complaints: number } | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    let checking = false
    async function check() {
      if (document.hidden || checking) return
      checking = true
      try {
        const status = await api<{ version: string | null; orders: number; feedback: number; complaints: number }>(
          '/publication', role, { signal: controller.signal })
        if (controller.signal.aborted || !status.version) return
        if (typeof status.orders === 'number') setCoverage(status)
        if (lastPublication.current && lastPublication.current !== status.version) setRevision(value => value + 1)
        lastPublication.current = status.version
      } catch {
        // The page's own API requests surface connection failures.
      } finally { checking = false }
    }
    void check()
    const timer = window.setInterval(() => void check(), 15_000)
    document.addEventListener('visibilitychange', check)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [role])
  const alerts = useApi<{ count: number }>('/alerts', role, revision)
  const active = entries.find(entry => entry.id === page)!
  function navigate(next: Page) {
    if (next !== 'imports') setStagedFile(undefined)
    setPage(next); setSidebar(false); setTicket('')
    window.history.replaceState(null, '', '#' + next)
    window.scrollTo(0, 0)
  }
  function switchRole(next: Role) {
    setRole(next); localStorage.setItem('novacart-role', next)
  }
  const common = { role, revision, publicDemo, refresh: () => setRevision(value => value + 1) }
  function imported(message: string) {
    setImportMessage(message)
    setFilters({})
    common.refresh()
    navigate('overview')
  }
  return <div className="app">
    <a className="skip-link" href="#main-content">Skip to main content</a>
    <aside className={'sidebar' + (sidebar ? ' open' : '')}>
      <button className="brand" onClick={() => navigate('welcome')}><Logo/><span><strong>NovaCart</strong><small>CX Command Center</small></span></button>
      <nav aria-label="Main navigation">{navigation.map(group => <div className="nav-group" key={group.group}>
        <h2>{group.group}</h2>{group.items.map(({ id, title, icon: Icon }) =>
          <button key={id} aria-current={page === id ? 'page' : undefined} onClick={() => navigate(id)}>
            <Icon size={17}/><span>{title}</span>{id === 'urgent' && !!alerts.data?.count && <span className="alert-badge">{alerts.data.count}</span>}
          </button>)}
      </div>)}</nav>
      <div className="sidebar-footer"><span className="local-dot"/>{accountEmail || (publicDemo ? 'Public demo' : 'Local workspace')}</div>
    </aside>
    {sidebar && <button className="nav-backdrop" aria-label="Close navigation" onClick={() => setSidebar(false)}/>}
    <div className="content">
      <header className="topbar"><div className="topbar-path">
        <button className="icon-button mobile-menu" aria-expanded={sidebar} aria-label="Toggle navigation" onClick={() => setSidebar(!sidebar)}><Menu size={21}/></button>
        <span>Workspace</span><span className="path-divider">/</span><strong>{active.title}</strong>
      </div><div className="topbar-actions">
        <button className="icon-button bell" aria-label={alerts.data ? alerts.data.count + ' urgent tickets' : 'Urgent response'} onClick={() => navigate('urgent')}>
          <Bell size={18}/>{!!alerts.data?.count && <span/>}
        </button>
        <select aria-label="Workspace view" value={role} onChange={e => switchRole(e.target.value as Role)}>
          <option value="admin">Admin workspace</option><option value="agent">Support Agent workspace</option>
        </select>
        {signOut && <button className="button" onClick={signOut}>Sign out</button>}
      </div></header>
      <main id="main-content" className="main">
        {publicDemo && <div className="notice">Public demo · Read-only workspace with synthetic data.</div>}
        {page === 'welcome' ? <Welcome navigate={navigate} enter={next => { switchRole(next); navigate(next === 'admin' ? 'overview' : 'tickets') }}/>
          : <>
            <div className="page-heading"><div><h1>{active.title}</h1><p>{active.description}</p></div>
              {page === 'overview' && role === 'admin' && <button className="button" onClick={() => navigate('imports')}><Database size={16}/>Manage data</button>}
            </div>
            {coverage && page !== 'test-data' && page !== 'imports' && <div className="notice">
              <span>{coverage.orders || coverage.feedback
                ? <>Shared workspace · {coverage.orders.toLocaleString()} orders · {coverage.feedback.toLocaleString()} feedback records · {coverage.complaints.toLocaleString()} complaints</>
                : 'Shared workspace has no published orders or feedback.'}</span>
              {role === 'admin' && !common.publicDemo && page !== 'overview' &&
                <button className="button subtle" onClick={() => navigate('imports')}>Data Hub</button>}
            </div>}
            {page === 'overview' && importMessage && <div className="notice" role="status">{importMessage} Operations and Insights now use this shared data.
              <button className="button subtle" onClick={() => setImportMessage('')}>Dismiss</button></div>}
            {page === 'overview' && <Dashboard {...common} onImport={role === 'admin' && !publicDemo ? () => navigate('imports') : undefined}
              views={entries.filter(entry => ['orders', 'tickets', 'urgent', 'responses', 'customers', 'analytics', 'delivery-risk'].includes(entry.id))
                .map(entry => ({ title: entry.title, open: () => navigate(entry.id) }))}/>}
            {page === 'imports' && <DataHub {...common} onImported={imported}
              onTest={() => navigate('test-data')} stagedFile={stagedFile}/>}
            {page === 'test-data' && <TestData role={role} publicDemo={common.publicDemo} onImport={file => {
              if (common.publicDemo) return
              switchRole('admin')
              setStagedFile(file)
              navigate('imports')
            }}/>}
            {page === 'orders' && <Orders {...common}/>}
            {page === 'order-tracking' && <OrderTracking {...common}/>}
            {['tickets', 'urgent', 'responses', 'intelligence'].includes(page) && <Queue key={page}
              mode={page as 'tickets' | 'urgent' | 'responses' | 'intelligence'} {...common} openTicket={setTicket}/>}
            {page === 'analytics' && <Analytics key={revision} {...common} filters={filters} setFilters={setFilters}
              onImport={role === 'admin' && !common.publicDemo ? () => navigate('imports') : undefined}/>}
            {page === 'assistant' && <Assistant key={revision} role={role} publicDemo={common.publicDemo}/>}
            {page === 'delivery-risk' && <DeliveryRisk {...common}/>}
            {page === 'reports' && <Reports {...common} filters={filters} setFilters={setFilters}/>}
            {page === 'evaluation' && <Evaluation {...common}/>}
            {page === 'customers' && <Customers {...common} openTicket={setTicket}/>}
          </>}
      </main>
    </div>
    {ticket && <TicketDrawer id={ticket} {...common} close={() => setTicket('')}/>}
  </div>
}

function Logo() { return <span className="logo" aria-hidden="true">N</span> }

function Welcome({ enter, navigate }: { enter: (role: Role) => void; navigate: (page: Page) => void }) {
  return <div className="welcome">
    <div className="welcome-intro"><Logo/><h1>Welcome to the NovaCart Customer Experience Command Center</h1>
      <p>Manage customer feedback, investigate complaints and coordinate support from one workspace.</p></div>
    <div className="button-row" style={{ marginTop: 16 }}>
      <button className="button primary" onClick={() => navigate('test-data')}><FileUp size={16}/>Test Your Data</button>
    </div>
    <Walkthrough chapters={chapters} navigate={navigate}/>
    <div className="welcome-grid">
      <section className="welcome-card"><span className="empty-icon"><CircleGauge size={21}/></span><h2>Admin workspace</h2>
        <p>Import data, monitor trends and approve customer response simulations.</p>
        <button className="button primary" onClick={() => enter('admin')}>Open admin workspace</button></section>
      <section className="welcome-card"><span className="empty-icon"><Ticket size={21}/></span><h2>Support Agent workspace</h2>
        <p>Review urgent complaints, update tickets and prepare customer responses.</p>
        <button className="button" onClick={() => enter('agent')}>Open agent workspace</button></section>
    </div>
    <p className="demo-note">You can switch demo roles at any time from the workspace menu.</p>
  </div>
}

createRoot(document.getElementById('root')!).render(
  <WorkspaceEntry>{(publicDemo, account, signOut) =>
    <App publicDemo={publicDemo} accountEmail={account?.email} signOut={signOut}/>}</WorkspaceEntry>
)
