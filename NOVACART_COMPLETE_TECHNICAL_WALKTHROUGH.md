# NovaCart CX Platform — Complete technical walkthrough

**Prepared for Ashwin | MVP repository audit | December 5, 2026**

This report describes the inspected working tree. Local verification, hosted behavior, and proposed production work are identified separately.

## 1. Project overview

NovaCart is a customer experience and delivery operations workspace. It links order and dispatch extracts with customer feedback so a support agent can investigate a complaint and a manager can measure recurring issues from the same records. The business problem is fragmented CSVs, repetitive manual lookups, and confusion between an observed delay, a complaint about a delay, and a predicted delay.

| User | Typical objective |
| --- | --- |
| Data engineer or Admin | Validate and publish Gold extracts once, review coverage, and inspect exception trends. |
| Support agent | Find a complaint, see customer and order context, prioritize review, and prepare a response. |
| Operations lead or mentor | Compare delivery outcomes, examine risk evidence, and review reports or a synthetic demo. |

The end-to-end workflow is **select CSVs → validate → confirm publication → link records and refresh the search index → inspect dashboards, tickets, predictions, and reports**. The intended benefits are faster investigation and consistent metrics. This project has no measured evidence of reduced handling time or improved customer satisfaction.

## 2. Technology stack

Versions are from the frontend lockfile or the inspected local Python environment. The Docker runtime versions are identified separately. Design rationales below describe the fit of the implementation.

| Technology | Version | Where and why it is used |
| --- | --- | --- |
| React / React DOM | 19.3.1 / 19.3.1 | Component-based UI and browser rendering in frontend/src. |
| TypeScript / React type definitions | 5.9.3 / 19.3.3 and 19.3.0 | Typed API responses, components, and build-time checks. |
| Vite / Node.js | 6.4.6 / local 24.14.1, Docker 22 | Development server, API proxy, and optimized static build. |
| Tailwind CSS / Vite adapter | 4.3.5 / 4.3.5 | Styling and build integration in frontend/src/style.css and frontend/vite.config.ts. |
| Recharts / Lucide React | 3.11.3 / 0.468.0 | Dashboard charts and shared interface icons. |
| Python / FastAPI | 3.12.7 / 0.115.14 | Typed HTTP APIs, validation, imports, analytics, and reports in backend/main.py. |
| Uvicorn / Pydantic | 0.55.0 / transitive | ASGI server and typed request validation. |
| SQLAlchemy / SQLite | 2.1.9 / 3.45.3 | ORM and a file-backed transactional store in backend/db.py. |
| SQLite FTS5 | Bundled with SQLite | Local indexed keyword retrieval and BM25 ranking in backend/search_index.py. |
| Pandas / NumPy | 3.1.2 / 2.5.5 | CSV normalization, tabular preprocessing, and numeric validation. |
| Python csv / python-multipart / python-dotenv | Standard library / 0.0.34 / 1.2.4 | Bounded temporary CSV parsing and exports, Data Hub multipart uploads, and backend configuration. |
| scikit-learn / joblib | 1.7.2 / 1.6.0 | Logistic Regression, evaluation metrics, and trusted model loading. A TF-IDF classifier pipeline is exercised in a test fixture. |
| ReportLab / pypdf | 4.5.1 / 7.2.0 | PDF generation and test-side PDF inspection. |
| HTTPX / pytest | 0.28.1 / 9.2.0 | API and failure-path tests. HTTPX also implements the optional OpenAI request. |
| OpenAI Responses API | Configured model, no active model in audit | Optional selection of themes grounded in retrieved evidence. |
| Docker / Render | Node 22 and Python 3.12 image stages | Build the frontend and serve it with FastAPI from one public demo service. |

Dependency definitions are in frontend/package.json, frontend/package-lock.json, requirements.txt, and Dockerfile.

## 3. System architecture

~~~text
React + TypeScript pages
        │ relative /api requests
        ▼
FastAPI → request validation → authorization
        │
        ├─ Data Hub → parse and merge sources → SQLite published records
        │                                      └─ SQLite FTS5 index + publication version
        ├─ Test Your Data → separate bounded in-memory analysis
        ├─ Orders / Support / Insights → shared SQLite records + available risk
        └─ Ask NovaCart AI → exact calculations + FTS5 → optional OpenAI themes
~~~

Vite proxies local frontend port 5173 to FastAPI port 8000. Docker builds the frontend and FastAPI serves those static files on the same origin as the APIs. React uses hash-based page navigation. FastAPI validates the request, applies access checks, and opens a database session. The UI displays loading, validation errors, and unavailable-data states. API failures include 403 for denied access, 404 for a missing record, 409 for conflicts or duplicates, and 503 when indexing fails.

SQLite is the source of truth. Orders and Feedback contain stable IDs and JSON attributes. Import, Dataset, SourceRow, and Extract record source data, precedence, provenance, and batch history. Activity stores support changes. Label and UrgencyLabel store review labels. DeliveryPrediction, OrderTracking, DeliverySettings, and WarehouseCutoff store risk and operational settings. FTS5 is a derived index. The importing tab refreshes on publication, and visible pages check the shared publication about every 15 seconds.

**Sources:** frontend/src/main.tsx, frontend/src/api.ts, frontend/vite.config.ts, backend/{main,db,datasets,search_index}.py.

## 4. Data engineering and Data Hub

1. Select up to 20 CSVs per batch, up to 10 MiB per file. Data Hub detects type from headers, supports header mapping, and previews validation warnings, sample rows, and extract differences. Preview does not publish.
2. The parser trims and normalizes values, recognizes supported date formats, and checks required IDs. It reports missing data, invalid dates or ratings, and duplicate IDs. Invalid optional dates or ratings can be omitted while the rest of the row remains usable. The administrative parser supports UTF-8 and a Windows-1252 fallback.
3. Select an import mode and confirm. Order and feedback IDs are stable keys. Joined feedback links to orders by order ID and customer views use customer ID. Order-only sources take precedence over joined contributions for order fields. Source order and supplied fields matter when records overlap. Ticket work is retained.
4. The batch and rebuilt search index commit in one SQLite transaction. Failed validation or indexing prevents publication. Exact reuploads receive a conflict response. Further uploads are supported without multiplying the same stable IDs.

| Mode or schema | Meaning |
| --- | --- |
| **Append** | Add IDs absent from the active dataset and leave matching IDs alone. |
| **Update** | Add new IDs and merge changed supplied fields or source contributions. |
| **Replace** | Supersede one selected active source after confirmation. Other active sources can still contribute records. |
| **orders_analysis.csv** | Order ID, dates, customer or shipment dimensions, and historical outcome flags or delivery dates. Feeds observed performance. |
| **orders_at_dispatch.csv** | Order ID and dispatch-time features such as order and dispatch dates, amounts, item count, account age, lane load, carrier, service level, and destination. Feeds model scoring when eligible. |
| **feedback_with_orders.csv** | Feedback ID, text, order and customer links, timestamp, and optional rating, ticket/review flag, and order context. Feeds feedback, complaints, and related orders. |

**Test Your Data** uses a separate request and memory-only results. It detects the three supported schemas, reports accepted, rejected, and duplicate records, and returns a preview, charts, and a CSV download. Limits are 5 MB, 15,000 records, 64 columns, 30 seconds, one concurrent test, six tests per address per minute, and 20 per process per minute. An editable user can take the same file to Data Hub for a separate confirmed import. A public upload never becomes a shared publication.

**Sources:** backend/{imports,datasets,csv_testing,search_index,main}.py, frontend/src/{DataHub,TestData}.tsx. Routes include POST /api/datasets/batch/preview, POST /api/datasets/batch/confirm, GET /api/imports, and POST /api/test-data.

## 5. Admin portal

| Page | Data and API | Actions, output, and business value |
| --- | --- | --- |
| Welcome | Static walkthrough and workspace selector | Choose Admin or Support and learn where key workflows begin. |
| Overview | GET /api/overview, /api/delivery-risk, /api/publication | Review unique orders, feedback, complaints, urgency, ratings, observed performance, and available predictions. Open the related work queues. |
| Data Hub | /api/imports, /api/datasets/{id}, /api/datasets/batch/{mode} | Validate and confirm multiple sources, review changes, and replace or delete a tracked source where authorized. |
| Test Your Data | POST /api/test-data | Analyze an isolated sample and download findings before deciding whether to publish it. |
| Orders | GET /api/orders plus protected settings and refresh routes | Filter lifecycle, risk, date, carrier, region, or origin. Review operational alerts and warehouse cutoff information. |
| Order Tracking | GET /api/order-tracking?order_id=… | Search one exact ID and inspect recorded milestones, complaint count, risk, and source freshness. |
| Analytics | GET /api/overview and POST /api/ask | Filter trends and compare complaints, ratings, repeats, regions, carriers, and observed outcomes. The quick Ask control counts complaints. |
| Delivery Risk | GET /api/delivery-risk and protected POST to the same route | Compare historical holdout, new dispatch, or externally supplied scores. Review score distribution, coverage, risk cutoff, and held-out evaluation. |
| Complaint Intelligence | GET /api/tickets, /api/overview, /api/evaluation and POST /api/intelligence | Review category, urgency, recommendations, and uncertain cases. Editable workspaces can reprocess selected tickets. |
| Model Evaluation | /api/evaluation, /api/evaluation/template, /api/evaluation/labels | Download an annotation sheet, import verified labels where authorized, and inspect per-class metrics and mistakes when eligible. |
| Ask NovaCart AI | POST /api/assistant | Ask supported questions, filter dates, and inspect exact calculations, ranked themes, source IDs, and evidence. |
| Reports | GET /api/reports/complaints, /analytics, /pdf | Download complaint rows, grouped analytics, or a PDF with operational charts and evidence. |

The sidebar is shared. Admin and Support are workspace views, with protected actions enforced separately by the backend.

## 6. Support Agent portal

| Page | Workflow |
| --- | --- |
| Tickets | Filter/search GET /api/tickets, open GET /api/tickets/{id}, review category and recommendation, and update status, assignment, or notes through PATCH in an editable workspace. |
| Urgent Response | GET /api/tickets?urgent=true selects unresolved High complaints. Use it to prioritize verification before contacting a customer. |
| Response Drafts | Select up to five distinct tickets. POST /api/responses/draft returns editable templates. Admin approval through the simulation endpoint writes audit events and sends no message. |
| Customer 360 | GET /api/customers and /api/customers/{id} link customer orders, feedback, tickets, and activity. |
| Order Tracking | Check the shipment record, expected date, and observed milestones before promising a delivery update. |

For a complaint, check the order and previous contacts, inspect the suggested action, assign the case, document what was verified, and choose the correct status from New, Pending, Waiting, or Resolved. A risk score can guide investigation. It does not establish what happened. In public mode, agents can browse records and preview drafts. Operational writes and response simulations are blocked.

**Sources:** frontend/src/TicketViews.tsx and backend/{main,operations,intelligence}.py.

## 7. Order Tracking

Tracking reads the same published Order row as Orders and counts active complaint records linked by exact order ID. It shows the reported status and a separately derived lifecycle. The lifecycle considers observed delivery, imported statuses, dispatch dates, and an overdue promise rule. A source can still report “in transit” when the application flags a missed promise.

The timeline only includes recorded order placement, dispatch, and delivery milestones. Date-only imports stay date-only. Where all times have offsets, the backend can order them as instants. The promised date appears separately as a commitment. Active CSV filenames, declared source dates or the latest available milestone date, and the last successful refresh distinguish data freshness from delivery timing. Missing signals and risk scores remain unavailable.

The exact lookup refreshes about every 30 seconds while visible, stops when hidden or closed, and reflects newly published updates on refresh. On network failure the UI can retain the last result and display an error. This is **tracking from imported data**. The code has no carrier API, live locations, or tracking scans.

**Sources:** backend/order_delivery.py, frontend/src/OrderTracking.tsx, GET /api/order-tracking.

## 8. AI and machine learning

### Dispatch-stage delivery risk

- **Model:** scikit-learn Logistic Regression, based on the analysis retained in 06_model.py. Training uses unique labeled orders and a chronological split with the test period beginning October 2025.
- **Inputs:** order and dispatch dates as elapsed calendar days, order amount, discount, item count, first-order flag, account age, lane-load ratio, category, carrier, service level, and shipping region. Preprocessing uses numeric coercion, valid dates, training-derived category indicators, a training amount percentile, and derived binary facts. Unknown categories contribute no learned indicator for that field.
- **Leakage controls:** inference uses an explicit feature allowlist and shared preprocessing. Was-late, outcome-known, actual delivery dates, and days late are outside the feature matrix. Labels are used separately for training and evaluation. Uploaded CSV analysis does not retrain the model.
- **Output:** probability of late delivery. Historical scores link by order ID and dispatch day. New scores require a valid feature row, an unseen ID, and a dispatch day after the artifact source window. Supplied scores have separate provenance. The provisional default is 10%.
- **Observed local artifact:** models/delivery-risk/dispatch-lr-20261204T232757528270Z-b32114d1.joblib. The loaded artifact reports 13,112 training orders, 6,015 held-out orders, ROC AUC 0.6914, 2,015 false alarms, and 248 missed late orders at 10%. There were 773 actual late orders in the holdout. These are historical evaluation results, with no production calibration claim. Public dashboard model loading is disabled. Isolated public CSV scoring requires explicit model opt-in and a trusted artifact.

### Complaint category, urgency, recommendations, and drafts

| Component | Actual implementation and evidence |
| --- | --- |
| Complaint category | Uses an imported category when provided. Otherwise applies a configured classifier if available, or regex rules for late delivery, missing order, damage, wrong item, and billing/refund. Ambiguous or unmatched cases can be marked Unclassified or review-needed. |
| Optional complaint artifact | Loaded through NOVACART_MODEL_PATH. Expects a trusted joblib file exposing predict on raw texts, with optional predict_proba. The test suite trains a small TF-IDF plus Logistic Regression fixture. No complaint artifact was configured in the audited workspace, so there is no actual training-population evaluation or production accuracy to report. |
| Urgency | Explicit high-impact signals such as duplicate charges, fraud, or hazards yield High. Otherwise supported supplied urgency can apply. Category signals can produce Medium, and the default is Low. This logic is rule-based. |
| Recommendations | Mapped investigation suggestions, such as verify tracking, inspect a transaction, or confirm replacement eligibility. Repeated contacts are flagged separately. Suggestions require human judgment. |
| Response drafts | Fixed Python templates may use customer and order context. Editable previews and approved simulation are implemented. There is no LLM dependency or sending integration for drafts. |
| Evaluation | Verified category and urgency labels can produce precision, recall, F1, support, a confusion matrix, and examples of errors. Category and urgency label tables are currently empty in the audited database. A classifier score below 0.60 can trigger review when that score is available. |

**Sources:** backend/{delivery_model,delivery,order_delivery,intelligence,main}.py, 06_model.py, and tests/test_delivery_model.py. No order-stage prediction artifact is configured.

## 9. Ask NovaCart AI and retrieval

Publishing indexes nonempty active feedback, category, carrier, and region in SQLite FTS5. The index links feedback and order IDs, dates, the source file, and batch provenance, and limits indexed text to the first 8,000 characters. The assistant recognizes supported questions, builds parameterized keyword queries, applies available scope filters, and returns up to six ranked feedback candidates. It can cite evidence IDs, record dates, active sources, and publication version.

Order totals, historical late counts, and carrier/region rankings use database records queried through SQLAlchemy and deterministic Python aggregation. FTS retrieval and its filters are executed in SQL. The model does not generate SQL or calculate counts. Supported requests include late-order counts, rankings for carrier/region, complaint volumes and categories, matching feedback, and review priorities. Unsupported scopes or calculations can be declined. Coverage depends on the recognized intent and available data.

With OpenAI off, exact calculations, retrieval, and local theme summaries work. If enabled and configured, the Responses API receives fixed topic labels and temporary evidence references. The raw feedback, raw question, customer details, and record IDs remain local. Returned references are checked against the provided themes. Failures fall back to local results. This is keyword retrieval with optional grounded generation. No embeddings, vector database, or verified live OpenAI call were found. The separate legacy POST /api/ask counts complaints, including complaints about lateness. Use POST /api/assistant for actual late-order counts.

**Sources:** backend/{assistant,search_index,operations}.py and frontend/src/Assistant.tsx.

## 10. Analytics and reporting

| Metric or output | Calculation and data source |
| --- | --- |
| Total orders | Count of published Order rows, with one stable order ID across merged order and joined extracts. The Overview total is workspace-wide. |
| Feedback and complaints | Count active feedback IDs. Complaints use the complaint flag or the ingestion decision when a flag is absent. Complaint charts group active cases by date, category, urgency, status, carrier, or region. |
| Urgent cases and repeats | High urgency and status other than Resolved. Repeat flags use another active complaint with the same customer ID or order ID. |
| Observed delivery performance | Late / (late + on-time). Uses known order labels or available delivered/promised dates. Unknown outcomes stay outside the denominator. Carrier and region comparisons use the same rule within each group. |
| Ratings and linked outcome cohorts | Counts valid ratings and computes their arithmetic mean. Linked feedback is grouped by the order’s observed outcome. Missing ratings stay outside the mean. |
| Risk | Counts score coverage and scores meeting the cutoff. Cohort and version provide context. A predicted probability is distinct from recorded lateness. |
| Downloads | Complaint CSV contains filtered rows. Analytics CSV contains grouped feedback/complaint measures and limitations. PDF adds observed delivery charts, evaluation context, and operational recommendations. The PDF risk subset uses supplied predictions. |

The local Gold publication was verified at **19,983 unique orders, 5,263 feedback records, 2,094 complaints, 2,052 late outcomes of 19,127 known outcomes, and 6,015 linked historical risk scores**. These counts describe this uploaded extract, not customer-wide performance.

**Sources:** backend/{operations,delivery,main,pdf_reports}.py and frontend/src/{DataViews,SprintViews}.tsx.

## 11. Security and access control

- Public mode uses a separate temporary SQLite database seeded with synthetic records. Backend middleware blocks write methods except the allowlisted read-only analysis, question, and draft-preview POST routes. Persistent imports and ticket updates are blocked even if a browser supplies the Admin role header.
- Local loopback use can trust the selected Admin role when no server token is configured. Remote private API access is gated by a backend-configured bearer token. There is no individual login, password system, or per-agent authentication session. The browser keeps the role choice locally and the optional workspace token in memory.
- Public CSV analysis applies size, row, time, concurrency, and rate limits. Files stay temporary and are excluded from publication and FTS. Administrative imports can contain customer text. Limit access to the database and exported reports. Use trusted joblib artifacts only.
- Customer messages and payments remain human-controlled. Public authorized permanent uploads and a deployed password-protection flow were not verified.

**Sources:** backend/{access,db,main,csv_testing,public_demo}.py and frontend/src/api.ts.

## 12. Deployment

Docker builds with Node 22, installs backend dependencies in a Python 3.12 image, and starts Uvicorn as a non-root user. FastAPI serves the Vite bundle on the same origin. The deployment defaults to public demo mode and reads PORT, falling back to 10000. The Docker context excludes database files, environment files, CSVs, and model artifacts.

| Configuration | Purpose |
| --- | --- |
| NOVACART_DATABASE_URL, NOVACART_STATIC_DIR, PORT | SQLite connection, built frontend directory, and hosted port. |
| NOVACART_PUBLIC_DEMO, NOVACART_ADMIN_TOKEN | Synthetic read-only demo or optional private workspace authentication token. |
| NOVACART_MODEL_PATH, NOVACART_DELIVERY_MODEL_DIR, NOVACART_CSV_TEST_MODELS | Trusted model paths and explicit isolated-public-scoring opt-in. |
| NOVACART_AI_ASSISTANT_ENABLED, NOVACART_LLM_MODEL, OPENAI_API_KEY | Optional server-only OpenAI configuration. Disabled in the audited local environment. |

For local development, run Uvicorn on port 8000 and Vite on 5173 as documented in README.md. Local SQLite persists when its file is kept. The public service is designed for disposable synthetic data. Render Free filesystem storage is ephemeral. A supported production database, migration and backup processes, and user-level access control require further work. The latest local working tree contains unpublished changes. The hosted status request timed out during this audit, so the hosted revision and feature parity remain unverified. Earlier hosted smoke testing confirmed public read-only mode and temporary feedback analysis.

**Sources:** Dockerfile, .dockerignore, .env.example, README.md, and backend/db.py. [Render Free storage limits](https://render.com/docs/free)

## 13. Testing and verification

**49 backend tests passed, zero failed, four warnings** on December 5, 2026. Warnings concerned Starlette’s test client and single-label scikit-learn test fixtures. The latest recorded frontend production build passed using TypeScript checking and Vite’s runner config loader on Windows. This documentation audit did not deploy or build a new hosted image.

| Suite | Coverage |
| --- | --- |
| tests/test_workflows.py | CSV linking, preview/confirm, duplicates, atomicity, archived records, support operations, exports, and schema migration. |
| tests/test_csv_testing.py | Schema detection, file limits, invalid data, duplicate IDs, historical rates, downloads, and outcome leakage checks. |
| tests/test_delivery_model.py, tests/test_order_delivery.py | Feature preparation, train/test separation, predictions, alerts, lifecycle, and warehouse cutoff handling. |
| tests/test_tracking.py | Lookups and 404s, import updates, missing dates, timestamp ordering, provenance, and linked risk. |
| tests/test_public_demo.py, tests/test_assistant.py | Public write restrictions, private access, exact counts, search publication rollback, OpenAI response fixtures, and fallback. |

The local app was previously smoke-tested with Gold imports, report downloads, and a tracking lookup with historical risk. Live OpenAI, real carrier tracking, message delivery, hosted memory under load, and comprehensive browser automation were not verified.

## 14. Complete user journeys

| Scenario | Inputs, actions, and outputs |
| --- | --- |
| **A. Publish Gold data** | Admin selects the three extracts in Data Hub, validates the schemas, reviews duplicate and change counts, and confirms once. The transaction updates shared records and FTS. Overview refreshes. |
| **B. Investigate delivery** | Admin filters Analytics by period, carrier, or region. Compare late rate with known outcome coverage. Open Delivery Risk for the separate prediction cohorts and available evaluation. |
| **C. Investigate a complaint** | Agent opens a Ticket, checks order and customer history, reviews related contacts and recommended actions, adds a note, and updates status where permitted. Preview a draft if useful. |
| **D. Track an order** | Enter an order ID from Orders on Order Tracking. Inspect imported status, recorded milestones, promised date, linked complaints, and any model score. Check the source and refresh time. |
| **E. Ask a question** | Manager asks “How many orders were delivered late?” and checks the recognized scope and calculated answer. Ask about damaged items to inspect retrieved feedback IDs and sources. |
| **F. Generate a report** | Admin applies report filters and downloads the complaints CSV for case review, analytics CSV for grouped feedback, or PDF for an operational briefing. Check metric definitions and coverage before sharing. |

## 15. Business recommendations

Use Urgent Response to organize human review of high-priority cases. Compare carriers and shipping regions using both volume and known-outcome coverage so a small group does not dominate a decision. Use imported shipment dates to verify suspected delays, review repeat contacts before drafting an update, and use complaint patterns to choose issues for deeper investigation. Publish shared extracts once to reduce repeated spreadsheet work. Treat the 10% risk threshold as a starting point for evaluation against real review capacity and the cost of missed delays.

## 16. Limitations and future improvements

| Status | Scope |
| --- | --- |
| Implemented and verified | Local ingestion, shared records, public write blocking, complaint rules, delivery holdout scoring, imported tracking, exact analytics, local retrieval, and exports. |
| Implemented with limited verification | Optional OpenAI and complaint model adapters are exercised using fixtures. Hosted parity, sustained load, and new live model performance still require verification. |
| Future work | Carrier APIs, actual live scans, user accounts and finer permissions, durable cloud data and backups, richer monitoring, external notifications, OCR, and more verified labels or order-time snapshots. |

Operational alerts already exist in the workspace. Sending external alerts or customer messages is outside the MVP. Observed associations and model scores can guide investigations but do not establish causes.

## 17. AI Engineer contribution

The application demonstrates turning a business question into measurable outcomes, linking customer and order data, designing transparent NLP rules, integrating trained dispatch inference, and exposing results through APIs and dashboards. It also demonstrates preventing feature leakage, building evidence-grounded keyword retrieval, testing optional API integration and fallback, and protecting the synthetic deployment. In a presentation, distinguish those integration and verification responsibilities from original model research in 06_model.py. The repository alone does not establish individual ownership of every component.

## 18. Presentation outline for Ashwin

Each script is written for approximately 45–60 seconds with a demonstration pause.

### Slide 1 — NovaCart CX Platform

- Shared order, delivery, and feedback workspace
- Admin and support workflows
- One data publication for all views
- Synthetic public demo and editable local mode

**Visual:** Welcome screen followed by Overview.

**Speaking script:** “NovaCart is an operations workspace that connects order extracts, dispatch information, and customer feedback. The goal is to make a case easier to investigate and make recurring problems easier to measure. We publish the files once through Data Hub. After that, the same records power the order list, support tickets, charts, and reports. An admin can inspect what was imported, while an agent can open one complaint and find its order context. For this demonstration I’ll use synthetic records, and I’ll point out which features are available in the editable workspace.”

### Slide 2 — The problem and the users

- Spreadsheet lookups across multiple extracts
- Repeated imports and duplicate-count risk
- Separate feedback, outcomes, and predictions
- Shared workflow for data, support, and operations teams

**Visual:** Three Gold files converging on one workspace.

**Speaking script:** “An order extract can tell us when something shipped. A feedback extract can tell us what the customer experienced. Without joining them, agents have to look up the same order in multiple places, and managers may count the same shipment more than once. NovaCart identifies stable orders and feedback entries, then links them by order ID. That gives each team a view suited to its job. The data engineer publishes, the agent verifies a complaint, and the operations lead checks trends. We keep reported complaints, observed late deliveries, and predicted risk separate because they answer different questions.”

### Slide 3 — Architecture and technology

- React and TypeScript frontend
- FastAPI validation and access checks
- SQLite publication and FTS5 retrieval
- Local Vite proxy and single Docker service

**Visual:** Architecture diagram from Section 3.

**Speaking script:** “The browser uses React and TypeScript, and calls FastAPI through relative API URLs. Locally, Vite forwards API calls to the Python process. In Docker, FastAPI serves the compiled React files as well. SQLite stores the orders, feedback, activity, and import metadata. The feedback search index is derived from those same records and publishes with them. The application can then return charts, ticket details, model scores, or indexed evidence without maintaining different datasets per page. This arrangement fits a single-service MVP and keeps the path from a source CSV to a dashboard result easy to trace.”

### Slide 4 — Data Hub and publication

- Detect and validate supported Gold schemas
- Preview accepted records and warnings
- Append, update, or replace a source
- Commit records and index together

**Visual:** Data Hub preview and the publication confirmation.

**Speaking script:** “The Data Hub is where shared data enters the system. I can select several Gold extracts and see the detected types, mappings, sample data, and validation findings before confirming. Append adds new IDs. Update merges supplied changes. Replace supersedes a selected tracked source. The database checks exact reuploads and merges records under stable IDs. When the batch is confirmed, structured rows and the search index publish together. That means an indexing failure does not leave the assistant looking at a different dataset. Test Your Data is a separate path for temporary analysis and export.”

### Slide 5 — Admin and Support workflows

- Overview and Analytics share publication counts
- Ticket queue and Customer 360 connect context
- Status, assignment, and notes in editable mode
- Drafts and simulation require human review

**Visual:** Overview beside a ticket and Customer 360 view.

**Speaking script:** “The Admin overview is the starting point for complaint volumes, ratings, urgency, and delivery performance. An agent works from the active ticket queue instead. They can filter tickets, see which customer and order are linked, and check whether there have been repeat contacts. In an editable workspace they can document what they verified, assign the case, and change its status. Response drafts come from a fixed template and are reviewed by a person. An approved simulation records activity without sending a customer message. The public demo lets us show the investigation while keeping shared records read-only.”

### Slide 6 — Complaint rules and delivery ML

- Labeled complaint rules and optional classifier
- Dispatch-only Logistic Regression inputs
- Chronological holdout and explicit coverage
- Provisional scoring cutoff and human review

**Visual:** Complaint explanation next to Delivery Risk evaluation.

**Speaking script:** “There are two distinct analytical tasks. Complaint intelligence labels themes and urgency using explainable rules in this workspace. A classifier adapter exists, but there is no configured complaint artifact here. The delivery model is Logistic Regression. It uses inputs known at dispatch and holds back a later time period for evaluation. We show the risk estimate and any observed outcome separately. The local holdout had an AUC of about point six nine one, which describes ranking performance on that sample. The ten percent cutoff is provisional. Agents should verify the evidence before using it to decide what to investigate.”

### Slide 7 — Order Tracking

- Exact ID lookup against published orders
- Only dated milestones from actual imported records
- Promised date and risk displayed separately
- Source freshness and visible-page polling

**Visual:** Order Tracking with an imported delivered order and its provenance.

**Speaking script:** “Order Tracking shows what the workspace knows about a shipment at the time of lookup. I enter an exact order ID, then see the recorded state, carrier, destination, promised date, and any reported delivery. The timeline is built only from milestones that have dates in the import. A promised date is useful for comparison, but it is not a recorded event. I can also see the linked complaint count and any known risk estimate. The page checks for changes about every thirty seconds while visible. Its freshness reflects the last lookup and import, not a live carrier feed.”

### Slide 8 — Ask NovaCart AI and evidence

- Deterministic counts from published records
- FTS5 keyword retrieval with evidence IDs
- Optional OpenAI theme selection
- Local answers and fallback work independently

**Visual:** A late-order count answer and a separate feedback evidence result.

**Speaking script:** “Ask NovaCart AI answers two different kinds of questions. For an order count, it reads the published database and calculates the number with the application’s outcome rules. For a feedback question, it looks up relevant records through the SQLite text index. The result includes evidence IDs and source context so the answer can be checked. OpenAI is optional and currently disabled here. If configured, it can choose supported themes from fixed labels and temporary references. Raw feedback and record IDs stay local. I’ll demonstrate both a count and an evidence lookup, because neither requires an external model call.”

### Slide 9 — End-to-end demonstration

- Validate and publish the Gold extracts once
- Open a ticket, customer history, and tracked order
- Ask a question and check the evidence
- Export a filtered CSV or PDF

**Visual:** Walk through Data Hub → Overview → Ticket → Tracking → Assistant → Reports.

**Speaking script:** “I’ll start with Data Hub and show the three extracts as one batch. After validation, I’ll confirm the import and return to Overview. From there I can open a support ticket and follow its order and customer context. Next I’ll look up a tracked order and compare its promise with the dates the source actually recorded. I’ll ask the assistant for the late-order count and show where it found its evidence. Finally, I’ll download a report. At each step, we are looking at the same publication, and there is no need to upload a second copy for a different page.”

### Slide 10 — Results, limitations, and next steps

- 49 backend tests passed
- Frontend production build passed
- Shared data and rollback tested locally
- Production controls and model validation remain

**Visual:** Local verification table with counts, model metrics, and a limitations column.

**Speaking script:** “The local Gold run connected almost twenty thousand unique orders with more than five thousand feedback records. The backend suite passed forty-nine tests, and the frontend production build passed. That gives us a working path from import to support investigation and reporting. It does not tell us how the app will perform under production traffic, or whether the current risk threshold is right for a carrier team. For a production pilot, I would first add individual access controls, durable storage, tested backups, and monitoring. I’d then review the risk threshold against operational costs and collect more verified complaint labels.”
