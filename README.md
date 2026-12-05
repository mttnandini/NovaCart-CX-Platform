# NovaCart CX Platform

A customer experience and operations command center for feedback imports, complaint triage, ticket follow-up, order delivery risk, and reporting.

## Architecture

| Layer | Responsibility |
| --- | --- |
| `frontend/` | React and TypeScript interface. Vite serves local development and builds static assets. Recharts renders analytics. |
| `backend/main.py` | FastAPI routes for imports, tickets, analytics, order tracking and PDF/CSV exports. |
| `backend/db.py`, `backend/datasets.py` | SQLAlchemy with SQLite. Imports track source records and merge stable order and feedback IDs. |
| `backend/intelligence.py` | Rule-based complaint triage and an optional trusted complaint classifier. |
| `backend/delivery_model.py`, `backend/order_delivery.py` | Separate Logistic Regression dispatch model, evaluation and order lifecycle. |

The frontend uses relative `/api` URLs. Vite proxies those requests to FastAPI during development. In the Docker deployment, FastAPI serves the built frontend and API on the same origin.

## Environment

All settings are optional for local development. Copy `.env.example` to `.env` only when you need to change a setting. Leave local artifacts and data out of Git and the Docker image.

| Variable | Default and purpose |
| --- | --- |
| `NOVACART_DATABASE_URL` | Defaults to `sqlite:///./novacart.sqlite3`. Set a PostgreSQL URL for a persistent hosted workspace. Public demo mode uses its own temporary SQLite database. |
| `NOVACART_MODEL_PATH` | Unset. Path to the optional trusted complaint classifier artifact. |
| `NOVACART_DELIVERY_MODEL_DIR` | `models/delivery-risk/`. Trusted local directory for versioned dispatch models. |
| `NOVACART_PUBLIC_DEMO` | Off for local development. Set to `1` for a read-only public demo using synthetic data. Both local model artifacts are disabled in this mode. |
| `NOVACART_CSV_TEST_MODELS` | Off by default. Set to `1` to permit trusted server-side artifacts for isolated CSV inference in public demo mode. Regular demo views continue to use their existing model restrictions. |
| `NOVACART_SQUAD_B_CSV_MODEL` | Enabled in the demo Docker image. Uses verified Squad B dispatch coefficients for temporary CSV analysis. Shared Delivery Risk and complaint classification continue to use their own configurations. |
| `NOVACART_SUPABASE_URL` | HTTPS project URL for Supabase Auth in the private workspace. |
| `NOVACART_SUPABASE_PUBLISHABLE_KEY` | Supabase publishable API key (`sb_publishable_…`) for sign-in and account verification. |
| `NOVACART_PUBLISHER_IDS` | Comma-separated Supabase Auth user UUIDs. Only these accounts can open the private workspace and publish CSVs. |
| `NOVACART_AI_ASSISTANT_ENABLED` | Off by default. Enables optional OpenAI synthesis. Exact counts and local feedback retrieval remain available without it. |
| `NOVACART_LLM_MODEL` and `OPENAI_API_KEY` | Required for optional OpenAI synthesis. Set them on the backend. Use a model that supports the Responses API and JSON output. |
| `NOVACART_STATIC_DIR` | Unset for Vite development. Set to `frontend/dist` to serve the production frontend from FastAPI. Docker sets this automatically. |
| `PORT` | Defaults to `10000` in Docker. The hosting provider can supply a different port. |

## Run locally

Use Python 3.12 and Node.js 20.19+ or 22.12+. Run these commands from the project root in PowerShell.

Backend:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Frontend, in a second terminal:

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
```

Open http://127.0.0.1:5173. The API reference runs at http://127.0.0.1:8000/docs.

## Collaborate on GitHub

Create an empty **private** GitHub repository named `NovaCart-CX-Platform`. From this project directory, replace `YOUR-GITHUB-OWNER` with the owner of that repository. If you already have an upstream checkout elsewhere, use it to preserve its Git history.

```powershell
git init -b main
git add -- .gitignore .dockerignore .env.example Dockerfile README.md requirements.txt 06_model.py backend frontend tests examples
git status --short
git diff --cached --stat
git diff --cached
git commit -m "Prepare NovaCart CX Platform for team review and demo"
git remote add origin https://github.com/YOUR-GITHUB-OWNER/NovaCart-CX-Platform.git
git push -u origin main
```

After reviewing staged files and publishing, invite Mrunal by GitHub username from the repository’s **Settings → Collaborators**. [GitHub collaborator instructions](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/repository-access-and-collaboration/inviting-collaborators-to-a-personal-repository)

## Public demo on Render

Use one **Docker Web Service** connected to the private repository’s `main` branch. It serves React and FastAPI on one URL. Select the repository root, use `./Dockerfile`, keep Docker's default start command, set the health check path to `/api/health`, and keep auto-deploy off until you are ready. Set `NOVACART_PUBLIC_DEMO=1`, which the image also defaults to. The web service can be publicly accessible while the GitHub repository stays private. [Render Docker deployment](https://render.com/docs/docker) · [Render web services](https://render.com/docs/web-services)

Use a single instance without a persistent disk for Ashwin's demo. On startup it loads synthetic orders and complaints into separate temporary SQLite storage. Visitors can browse the walkthrough, Orders, tickets, analytics, reports, and draft previews. The server permits temporary uploads through **Test Your Data** and blocks changes to the application, including requests with the demo Admin role. The Docker image excludes model artifacts. Feedback testing uses rules if the classifier is unavailable, and delivery risk is unavailable without a trusted server-side dispatch artifact.

### Private persistent workspace on Render Free

Use the same Render Free Docker service with a Supabase Free project. In Supabase, choose **Connect → Session pooler** and copy the PostgreSQL URI for port 5432. This pooler supports IPv4 and the session settings NovaCart uses. URL-encode the database password when inserting it in the URI and append `?sslmode=require` (or `&sslmode=require` if the URI already has options). [Supabase connection guide](https://supabase.com/docs/guides/database/connecting-to-postgres)

In **Supabase → Authentication → Users**, provision two separate email/password accounts for Nandini and Mrunal. Copy each account's user UUID. Enable the email provider and disable public sign-ups and anonymous sign-ins for this project. [Supabase password authentication](https://supabase.com/docs/guides/auth/passwords)

Set these server-side Render environment variables when switching the service to the private workspace.

- `NOVACART_DATABASE_URL` is the Supabase Session pooler URI.
- `NOVACART_PUBLIC_DEMO=0` selects the authenticated workspace. Set `NOVACART_PUBLIC_DEMO=1` to serve the synthetic, read-only demo on this service.
- `NOVACART_SUPABASE_URL` is the HTTPS project URL.
- `NOVACART_SUPABASE_PUBLISHABLE_KEY` is the project's publishable key. The browser uses this key and the URL to sign in directly with Supabase Auth.
- `NOVACART_PUBLISHER_IDS` contains the two user UUIDs, separated by a comma.

In private mode, sign in with a named account, open **Admin workspace → Data Hub**, and select the orders, dispatch, and feedback CSVs together. Choose **Validate all files**, review the previews, and select **Confirm import and view Overview** once. All dashboards and exports require an allowlisted account. The browser keeps the access token in the current tab across reloads. Sign in again when the token expires. The database URL and publisher allowlist stay server-side. The public demo uses its own temporary SQLite database and synthetic records.

On startup, the database role needs permission to create the `novacart` schema and own its tables. Keep that schema out of Supabase's Data API exposed schemas. Startup creates missing tables, applies additive schema upgrades, and builds the search index for a new publication. A fresh project starts empty. To populate it, reimport the source CSVs through Data Hub. Copying existing SQLite ticket activity, labels, and import history would require a separate data migration.

The current workspace measured about 70 MB for NovaCart tables and indexes in a disposable PostgreSQL database, or 79 MB including PostgreSQL system tables. That fits Supabase Free's 500 MB per-project database quota. Imports retain parsed source rows and extract snapshots, so size grows with import history. Original CSV files are temporary uploads and consume no Supabase object storage. [Supabase pricing](https://supabase.com/pricing) · [Database and disk size](https://supabase.com/docs/guides/platform/database-size)

To smoke-test the public configuration locally after building the frontend, use a separate PowerShell terminal:

```powershell
$env:NOVACART_PUBLIC_DEMO = '1'
$env:NOVACART_STATIC_DIR = 'frontend/dist'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

Open <http://127.0.0.1:8001> and check that it labels the synthetic public workspace.

## Test Your Data

Open **Test Your Data** at <http://127.0.0.1:5173/#test-data>. In the public configuration above, use port `8001`. Select a dataset type, upload a synthetic CSV, and choose **Analyze CSV**. The page shows a preview, valid, rejected and duplicate counts, validation findings, charts, and a results CSV download. A duplicate ID keeps its first valid row. Optional blank metadata does not invalidate a row. Invalid ratings are reported and omitted while the feedback text is still analyzed.

| Gold schema | Test Your Data mode | Synthetic demo file |
| --- | --- | --- |
| `feedback_with_orders.csv` | **Customer feedback**. Requires feedback ID and text. Shows category, rule-based urgency, classification source, and suggested action. | [Synthetic feedback](examples/synthetic_feedback.csv) |
| `orders_at_dispatch.csv` | **Dispatch orders**. Requires order ID and the dispatch feature columns listed on the page. Shows probabilities and risk levels when a trusted model is available. The default 10% cutoff is provisional. | [Synthetic dispatch](examples/synthetic_dispatch.csv) |
| `orders_analysis.csv` | **Historical order analysis**. Requires order ID and either known/late flags or promised/delivered dates. Shows observed outcomes, carrier and region comparisons, and coverage. Unknown outcomes stay outside the late-rate denominator. | [Synthetic historical orders](examples/synthetic_order_analysis.csv) |

The API accepts a raw UTF-8 comma-separated body with `Content-Type: text/csv` at `POST /api/test-data` with `kind=feedback`, `kind=dispatch`, or `kind=order_analytics`. Dispatch accepts an optional `threshold` from 0 to 1. Each file can contain up to 5 MB (5,000,000 bytes), 15,000 data records, and 64 columns. Split larger extracts and keep the header in each part. The request has 30 seconds to upload and analyze. Parsing and inference run in bounded batches, and only one test runs at a time. Rate limits are six tests per client address and 20 per service instance per minute. No uploaded files, input excerpts, or results are written to storage. The browser holds the result until you clear it or leave the page.

Local testing can use the existing model paths. To intentionally enable public-demo inference, set `NOVACART_CSV_TEST_MODELS=1` and supply a trusted artifact through the normal model settings. Visitors supply feature rows only. Test inference uses dispatch-time fields and does not train a model or look up historical outcomes by order ID.

## Publish data and ask NovaCart AI

1. In the editable **Admin workspace**, select the Gold files in **Data Hub**. The app detects order analytics, dispatch data and joined feedback. Review the validation results and confirm the batch once.
2. NovaCart publishes the structured records and a derived full-text search index in one transaction. If indexing fails, the previous publication stays available and the import can be retried. Identical uploaded files are detected by hash, and stable order and feedback IDs prevent duplicate records. Source replacements and removals update the same index. Open dashboards check for a new publication every 15 seconds, while the importing tab refreshes immediately.
3. In **Insights → Ask NovaCart AI**, try “How many orders were delivered late?”, “Which carrier has the most late deliveries?”, or “Show complaints about damaged items.” Answer cards show the calculated scope, publication, record IDs and active sources. Use the date inputs for a specific period. The observed late rate and counts only use recorded delivery outcomes. Unsupported calculations return an explanation.
4. OpenAI is optional. Set the assistant flag, API key and model in backend environment settings to enable it. NovaCart retrieves feedback locally and sends only fixed topic labels and temporary evidence references to the Responses API with storage disabled. NovaCart keeps the question, raw feedback, customer details and record IDs local. The response is validated against the selected evidence and cannot issue database commands. If OpenAI is unavailable or rate-limited, local calculations and evidence still work. [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)

Render's public demo mode uses only the seeded synthetic dataset and blocks persistent imports. Temporary Test Your Data outputs are never indexed.

## Standup walkthrough

1. **Public demo.** Open [NovaCart on Render](https://novacart-cx-platform.onrender.com). Select **Admin workspace** to see synthetic Overview, Orders, Ticket, and Analytics data. Open Delivery risk and Model evaluation to see actual configured coverage and honest unavailable states. Test Your Data results remain separate from these dashboards.
2. **Temporary CSV analysis.** Use the three synthetic files above. In feedback, show the urgency and recommended action for a billing complaint. In historical analysis, show the late rate and the count of unknown outcomes. In dispatch analysis, explain the provisional cutoff and show either scores or the model status, depending on the deployment. Download a results CSV.
3. **Support Agent workspace.** Filter the ticket queue by category, urgency, or status. Open an unresolved ticket, review its customer/order context, and preview a response draft. The public demo is read-only. Local editable mode supports status changes and review notes. Drafts remain decision support.
4. **Local Admin workspace.** Start both servers using **Run locally**. From Data Hub, select the linked feedback CSV or a complementary batch, validate it, and choose **Confirm import and view Overview**. Explore the shared records from Overview. Use Reports for PDF and CSV exports.

### MVP limitations

Public demo datasets are synthetic. A trusted complaint artifact is optional and rule fallback is labeled. Dispatch Logistic Regression estimates risk from dispatch-time features. Order-stage prediction remains unavailable until original order-time snapshots and verified outcomes are supplied. Held-out delivery results and verified complaint labels are displayed only when available. Suggested actions and draft text require human review.

**Phase 2 / OCR.** OCR is not implemented. Future work can add isolated extraction and preview for delivery receipts, shipping labels, and customer documents before a user confirms any derived fields.

## Verify the Data Hub and PDF export in Chrome

1. With both local servers running, open <http://127.0.0.1:5173/#imports> in Chrome and select **Admin workspace**.
2. Click **Choose CSV files** or drag files from File Explorer onto the drop area. For a multi-file check, select two or more of the Gold CSVs together. The Data Hub accepts customer feedback, order analytics, orders at dispatch, and joined feedback with orders.
3. Click **Validate all files** or **Validate preview** on an individual file. Check each detected type, mapping, warnings, and sample. Choose a different type or mapping when needed and validate again. Feedback needs a stable feedback ID and a mapped text column. Orders and joined files also need an order ID column. A blank order ID on one feedback row leaves that row unlinked.
4. Enter the source date if known. Choose **Append** to admit new stable IDs or **Update** to add IDs and merge supplied values into existing records. Preview compares the incoming extract to the previous active extract of its type and reports rows the selected mode will apply. A differently formatted extract with no effective changes can still be recorded for comparison. Click **Confirm import** to commit the batch together. The import history shows its batch ID, source date and applied row count.
5. Open <http://127.0.0.1:5173/#reports>, adjust filters if needed, and click **Download PDF**. Open the downloaded `novacart-cx-report.pdf` from Chrome's downloads. The report includes source coverage, complaint charts, priority and status breakdowns, data-quality findings, model status, and operational recommendations. CSV exports remain available.

The Data Hub accepts up to 20 files per batch and 10 MiB per file. CSV support includes UTF-8, Windows-1252, delimiter detection, and common header aliases. IDs are case-sensitive. Invalid dates and ratings are omitted while the rest of the row is retained. Preview is read-only. Exact files are deduplicated by type, with order-only types sharing the same deduplication scope. Order and feedback records are counted once per ID. Order-level sources take precedence over joined order values, and newer contributions supply values within the same precedence level.

Use **Preview**, **Replace**, or **Delete** on source-tracked inventory rows. Replacement takes one CSV and requires explicit confirmation. Deletion removes the source from active analytics and restores values supplied by other active sources when present. Ticket assignments, states, activity, responses, and human labels are retained. Go to **Tickets → Show archived tickets** to find previous complaints whose source is gone. The import history retains deleted and replaced entries. Imports from earlier versions are labeled **Legacy** because their row-level source provenance was unavailable. Legacy data remains active and is read-only in the inventory.

Explicit complaint flags are authoritative. Where the flag is absent or unknown, a complaint-category value or supported complaint text signal can identify a complaint. Map generic product categories to neither complaint category nor flag. Positive or unclassified feedback remains part of feedback totals. Rating analysis uses numeric ratings on a 1–5 scale. Imported tickets begin as New and activity is recorded from workspace operations.

## Classifier and evaluation

Rules provide an explainable urgency, category where supported, and suggested action. Ambiguous classifications can be reviewed in Complaint intelligence. For a locally trusted scikit-learn pipeline exported from the triage project, set `NOVACART_MODEL_PATH` in a root `.env` file and restart the backend. The adapter expects a joblib artifact exposing `predict(list[str])` over raw text, typically a fitted TF-IDF vectorizer and Logistic Regression packaged as a single pipeline. Only load artifacts you trust. The classifier integration point lives in `backend/intelligence.py`. Use **Complaint intelligence** to reprocess imported tickets.

Export a stratified review CSV from **Model evaluation**, fill `human_category` and/or `human_urgency`, mark reviewed rows `human_verified=yes`, and reimport the sheet as Admin. Keep the text digest in the export so the app can reject stale reviews if an extract changes the complaint. Category evaluation supports Rules and Classifier. Urgency evaluation scores the applied priority. The app reports precision, recall, F1, support, a confusion matrix and mismatches for verified labels it can score. Use independent holdout labels for classifier evaluation. Agents can record review notes separately in the ticket activity log.

## Delivery service

The dispatch model adapts the final Logistic Regression from the preserved `06_model.py` reference. Run the adapter from the project root after reviewing a trusted Gold extract:

```powershell
.\.venv\Scripts\python.exe -m backend.delivery_model 'C:\path\to\orders_at_dispatch.csv'
```

The command fits on known outcomes before October 2025 and evaluates October 2025 onward. Use `--test-from YYYY-MM` for another chronological split. Training writes a new version to `models/delivery-risk/` by default and leaves SQLite untouched. Use `NOVACART_DELIVERY_MODEL_DIR` to configure a different trusted local model directory. The adapter derives whole days from the order and dispatch calendar dates. Same-day dispatch-hour details, outcome fields and post-delivery fields are excluded from the model matrix.

Open **Delivery risk** to see held-out AUC and threshold counts. Import the matching Gold CSV as **Orders at dispatch** in **Data Hub** to link results to active orders and tickets. For a dispatch CSV already imported with an older app version, reapply it through the Data Hub as a new extract if its dispatch features are needed for new predictions. Historical scores come from held-out labeled orders. New scores require complete dispatch-time features, an unseen order ID and a dispatch date after the latest day in the training extract. Ticket details use the proposed 10% threshold. The dashboard threshold can be changed for exploration. Evaluation measures discrimination on the held-out sample and does not establish production readiness.

The **Delivery risk** page accepts an admin-supplied prediction CSV from the delivery team with `order_id,risk_probability,model_version,predicted_at,feature_columns`. Supply one order per row, a probability from 0 to 1, a timestamp with a time-zone offset, and pipe-separated dispatch-time feature names. The app validates the declared features against the allowlist in `backend/delivery.py` and checks order IDs, timestamps and duplicate predictions. This verifies the submitted file and feature declarations. The delivery team owns the training and scoring pipeline and its feature lineage.

Analytics and PDF reports use observed outcomes for late rates, with late orders divided by orders with known outcomes. The rating and support breakdown joins feedback and tickets to orders by order ID and shows sample counts. The risk dashboard displays **Not configured** when the selected source has no available order predictions. Retrospective Gold labels are used for supervised training, evaluation and descriptive reporting.

### Order Delivery Prediction

Open **Operations → Order Tracking** and enter an exact order ID from **Orders**. It reads the published workspace and refreshes the lookup about every 30 seconds while visible. The timeline includes only dated milestones from imported records. The promised delivery date appears separately, and older imports may show a dispatch date without a time. The page lists contributing CSV sources and uses declared source dates when available. If they are absent, the latest recorded milestone date is labeled as a fallback. Public mode supports read-only lookup against the synthetic demo data. This page uses local application data and does not call OpenAI or carriers.

Open **Operations → Orders**. Confirming an order or dispatch CSV in **Data Hub** tracks its orders by stable ID. Lifecycle uses the imported status and milestone dates. For an undelivered order, the lifecycle can show Delayed after the promised deadline. An offset-aware deadline uses its declared offset. Date-only deadlines are evaluated after the full day in the workspace time zone (America/New_York).

New dispatch scores are stored when eligible dispatch inputs or the model version change. Use **Refresh predictions** after placing a new artifact in the model directory or to backfill earlier imports. Dashboard reads do not retrain or rescore. A revised promise makes an earlier operational score unavailable until a new qualifying dispatch snapshot is scored. Historical holdout scores and external prediction files remain available in **Delivery risk**. Historical scores shown in Orders are retrospective and never open operational alerts.

The order-stage estimate requires historical order-at-receipt snapshots, original promises and verified outcomes joined by order ID. For warehouse checks, enter a verified daily cutoff and IANA zone per warehouse. The CSV must supply the matching `warehouse_id` and an `order_date` timestamp with offset. Cutoff checks indicate same-day eligibility and do not supply a delivery probability or assume a warehouse operating calendar.

Order alerts are internal. The 10% alert cutoff is provisional and can be changed by an admin. Drafts are editable previews and the Orders module does not send them. To inspect simulated orders, use unique sample order IDs and `is_simulated=yes` in an isolated workspace. Simulated alerts are excluded from the operational alert list.

## Persistence and limits

SQLite persists to `novacart.sqlite3` by default. Startup creates the source-tracking tables and adds a backward-compatible active flag to existing feedback. Existing rows remain active. Copy `.env.example` to `.env` to override the database URL.

Role selection switches views. Hosted private workspace permissions come from the signed-in Supabase account. Response approvals and simulations are recorded in the workspace database, and ticket status is updated separately through ticket operations. Use filters for specific dates, regions, categories, carriers, priorities or statuses.

## Verification

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm.cmd --prefix frontend run build
```

If the Windows sandbox blocks Vite's default config bundler from traversing parent directories, run `npm.cmd --prefix frontend run build -- --configLoader runner`.

Backend tests use isolated fixtures to cover batch detection, import atomicity, deduplication, lifecycle safety, reporting, and the existing support workflows. Fixtures never populate the workspace database. Reports use vector charts with up to eight labels per comparison and show up to ten unresolved high-priority tickets. For specific date or location questions, use the Analytics filters before asking.

Run `python -m pytest tests` for SQLite coverage. To include PostgreSQL, set `NOVACART_TEST_POSTGRES_URL` to a local test server URL with a role that can create databases. The suite creates and drops isolated test databases on that server.
