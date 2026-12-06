# 01 - System Design & Holistic Architecture

## 1. Vision & Core Requirements

The **Personal Ledger** is a modern personal finance management (PFM) and cash flow web application designed to:
- Automatically sync multi-institution financial records (checking, savings, credit cards, and brokerages) via **Plaid**.
- Ingest and backfill up to 24 months of historical financial records asynchronously without blocking the UI.
- Provide a **normalized single-entry ledger with transfer pairing** for accurate individual and family/household cash flow analysis (income, fixed/variable expenses, savings rate, and historical net worth).
- Support investment accounts (daily EOD holdings snapshots, cost basis, dividends/interest cash flow, and capital asset transfers).
- Deliver an interactive, visual financial dashboard (Sankey cash flow diagrams, historical net worth tracking, category drill-downs).
- Integrate a **Muse-style** proactive conversational AI agent to guide onboarding, bank linking, spending audits, and dynamic chart generation.

---

## 2. Holistic Architecture

The system follows an event-driven architecture with clean process boundaries between the Next.js frontend/BFF, the FastAPI API server, and the ARQ background worker pool:

```mermaid
flowchart TB
    subgraph Client["Frontend & BFF Layer (Next.js 15 / React 19 / TypeScript)"]
        UI["Ledger & Dashboard UI (Recharts / D3-Sankey / TanStack Table)"]
        Modal["Plaid Link Modal (react-plaid-link)"]
        AgentUI["Muse-Style Agent & Canvas (Vercel AI SDK Streaming UI)"]
        BFF["Next.js BFF Proxy (/api/* -> FastAPI)"]
    end

    subgraph APIProcess["API Server Process (FastAPI / Uvicorn)"]
        API["REST API & SSE Endpoints"]
        Auth["Auth & Household Isolation (Argon2id + HttpOnly Cookies)"]
        WebhookHandler["Plaid Webhook Receiver (ES256 JWT / JWKS Verified)"]
        Cipher["TokenCipher (Local AES-GCM Dev / AWS KMS Envelope Prod)"]
        AgentEngine["Muse Agent Orchestrator (Python LLM + Scoped Tools)"]
    end

    subgraph WorkerProcess["Background Worker Process (ARQ / Python Asyncio)"]
        SyncWorker["Plaid Transactions & Investments Sync Worker"]
        EnrichWorker["Categorization, Transfer Pairing & Snapshot Worker"]
        Cron["ARQ Built-in Cron (Daily Snapshots / Weekly Sync Fallback)"]
    end

    subgraph External["External Financial API"]
        Plaid["Plaid API (Transactions Sync + Investments)"]
    end

    subgraph Storage["Data & Messaging Tier"]
        DB[("PostgreSQL 16 (ACID Ledger + JSONB)")]
        Redis[("Redis 7 (ARQ Queue + Sync Locks + Pub/Sub + State Keys)")]
    end

    UI --> BFF
    Modal -->|public_token| BFF
    AgentUI -->|Chat & Tool Streams| BFF
    BFF -->|Same-Origin Cookies + SSE Stream| API

    API --> Auth
    API --> Cipher
    API --> DB
    API -->|Enqueue Jobs| Redis
    API <-->|Subscribe sync_progress + Read sync_state| Redis
    API --> AgentEngine
    AgentEngine --> DB

    Plaid -->|Webhooks: SYNC_UPDATES, HOLDINGS, INV_TX| WebhookHandler
    WebhookHandler -->|Verify ES256 JWT + Enqueue| Redis

    Redis -->|Consume Jobs| SyncWorker
    Cron --> SyncWorker
    SyncWorker -->|/transactions/sync & /investments/*| Plaid
    SyncWorker --> Cipher
    SyncWorker -->|Atomic Upsert + Snapshots| DB
    SyncWorker -->|Publish sync_progress + Set sync_state| Redis
    SyncWorker -->|Enqueue Enrichment| EnrichWorker
    EnrichWorker --> DB
```

> **Process Boundary Note:** FastAPI (`uvicorn`) and ARQ (`arq worker`) run in **separate OS processes** (and separate containers in production). They share the same Python codebase, Pydantic schemas, and SQLAlchemy models, **not** an in-memory event loop or DB pool. All live sync progress from ARQ to browser SSE streams bridges through **Redis Pub/Sub + a latest-state Redis key**.

---

## 3. Core Component Breakdown

### 3.1 Frontend & BFF Layer (Next.js 15, React 19, TypeScript)
- **Interactive Financial Dashboards:** Cash flow Sankey diagrams, monthly net savings, historical net worth charts, and virtualized transaction tables (`TanStack Table`).
- **Plaid Link Integration:** Uses `react-plaid-link` to open Plaid's secure OAuth/login modal without bank credentials ever touching our servers.
- **Next.js BFF Proxy (`/api/*`):** Proxies API and SSE requests to FastAPI on the same origin so **HttpOnly cookies** work seamlessly for both REST calls and native browser `EventSource` SSE connections without CORS or token-in-localStorage risks.
- **Typed API Client:** Generated directly from FastAPI's OpenAPI schema via `openapi-typescript`.
- **Muse-Style Agent Canvas:** Consumes structured streams from FastAPI using the Vercel AI SDK Data Stream Protocol to render interactive charts and action cards inline.

### 3.2 API Server & Security Plane (FastAPI / Python)
- **Authentication & Household Tenant Isolation:**
  - Built-in email/password authentication using **Argon2id** password hashing and signed session tokens stored in `HttpOnly`, `Secure` (prod), `SameSite=Lax` cookies.
  - Every API route, SQL query, and Muse AI Agent tool call enforces strict `household_id` scoping derived exclusively from the verified session (never trusted from client input or LLM arguments).
- **Secrets & Envelope Encryption (`TokenCipher`):**
  - Plaid `access_token`s are encrypted at rest before hitting PostgreSQL using `AES-256-GCM` with `AAD = connection_id` (pre-generated UUID).
  - Clean `TokenCipher` abstraction: `LocalAesGcmCipher` (32-byte key from `.env`) for local development; `AwsKmsEnvelopeCipher` (per-record Data Encryption Key via KMS `GenerateDataKey` + `key_version`) for production.
- **Plaid Webhook Receiver:** Verifies Plaid's `Plaid-Verification` **ES256 JWT** against cached JWKs from `/webhook_verification_key/get` and validates `request_body_sha256` against raw unparsed request bytes.

### 3.3 Asynchronous Worker Pipeline (ARQ + Redis)
- **Job Queue (ARQ on Redis):** Executes `INITIAL_BACKFILL`, `DELTA_SYNC`, `INVESTMENTS_SYNC`, `MANUAL_REFRESH`, `PERIODIC_SYNC`, and enrichment/transfer-pairing jobs asynchronously.
- **Locking & Coalescing:** Per-connection Redis distributed locks with `sync_dirty` coalescing flags prevent concurrent cursor corruption without dropping webhooks that arrive mid-sync.
- **Failure Persistence & Rate Limiting:** Terminal job failures are persisted in PostgreSQL (`sync_jobs`) since ARQ has no built-in Dead Letter Queue; per-institution API throttling uses a lightweight Redis token bucket.

### 3.4 Data Tier (PostgreSQL 16)
- Strict ACID relational ledger with explicit fixed-precision decimals (`NUMERIC(14, 4)` for fiat currency, `NUMERIC(20, 8)` for share/crypto quantities).
- Composite time-series indexes `(account_id, posted_date DESC)` and `(account_id, as_of_date DESC)` for sub-50ms analytical queries.
- `JSONB` columns (`raw_payload`, `ai_enrichment`) for unstructured Plaid metadata and LLM enrichment tags.

---

## 4. Comprehensive Data Schema (v1)

```mermaid
erDiagram
    HOUSEHOLDS ||--o{ HOUSEHOLD_MEMBERS : includes
    USERS ||--o{ HOUSEHOLD_MEMBERS : belongs_to
    HOUSEHOLDS ||--o{ INSTITUTION_CONNECTIONS : owns
    HOUSEHOLDS ||--o{ CATEGORIES : customizes
    INSTITUTION_CONNECTIONS ||--o{ ACCOUNTS : contains
    INSTITUTION_CONNECTIONS ||--o{ SYNC_JOBS : tracks
    ACCOUNTS ||--o{ TRANSACTIONS : records
    ACCOUNTS ||--o{ ACCOUNT_BALANCE_SNAPSHOTS : tracks_daily
    ACCOUNTS ||--o{ HOLDINGS : holds
    ACCOUNTS ||--o{ HOLDING_SNAPSHOTS : tracks_portfolio
    ACCOUNTS ||--o{ INVESTMENT_TRANSACTIONS : logs_activity
    SECURITIES ||--o{ HOLDINGS : represented_by
    SECURITIES ||--o{ HOLDING_SNAPSHOTS : valued_in
    SECURITIES ||--o{ INVESTMENT_TRANSACTIONS : traded_in
    CATEGORIES ||--o{ TRANSACTIONS : auto_categorizes
    CATEGORIES ||--o{ TRANSACTIONS : user_categorizes

    HOUSEHOLDS {
        uuid id PK
        string name
        string base_currency "USD"
        timestamp created_at
    }

    USERS {
        uuid id PK
        string email UK
        string password_hash "Argon2id"
        string display_name
        timestamp created_at
    }

    HOUSEHOLD_MEMBERS {
        uuid household_id PK,FK
        uuid user_id PK,FK
        string role "OWNER | MEMBER | VIEWER"
        timestamp joined_at
    }

    INSTITUTION_CONNECTIONS {
        uuid id PK
        uuid household_id FK
        uuid created_by_user_id FK
        string external_item_id UK
        string institution_id
        string institution_name
        jsonb products_enabled "transactions, investments"
        text encrypted_access_token
        text encrypted_dek "nullable in local dev"
        string iv
        string auth_tag
        int key_version
        string status "PENDING_INITIAL_SYNC | ACTIVE | REQUIRES_REAUTH | ERROR | DISCONNECTED"
        text sync_cursor
        boolean initial_update_complete
        boolean historical_update_complete
        timestamp consent_expiration_time
        string error_code
        text error_message
        timestamp last_successful_sync
    }

    ACCOUNTS {
        uuid id PK
        uuid connection_id FK "nullable for manual/offline accounts"
        uuid household_id FK
        string external_account_id "UNIQUE(connection_id, external_account_id)"
        string name
        string official_name
        string mask "last 4 digits"
        string type "DEPOSITORY | CREDIT | INVESTMENT | LOAN"
        string subtype "CHECKING | SAVINGS | CREDIT_CARD | 401K | BROKERAGE"
        string currency
        numeric current_balance "NUMERIC(14,4)"
        numeric available_balance "NUMERIC(14,4)"
        numeric credit_limit "NUMERIC(14,4)"
        boolean is_hidden
        timestamp updated_at
    }

    ACCOUNT_BALANCE_SNAPSHOTS {
        uuid id PK
        uuid account_id FK
        date as_of_date "UNIQUE(account_id, as_of_date)"
        numeric current_balance "NUMERIC(14,4)"
        numeric available_balance "NUMERIC(14,4)"
        string currency
        timestamp created_at
    }

    CATEGORIES {
        uuid id PK
        uuid household_id FK "nullable for system default categories"
        uuid parent_id FK
        string name
        string group_type "INCOME | FIXED | VARIABLE | TRANSFER | SAVINGS"
        string icon
        string color
    }

    TRANSACTIONS {
        uuid id PK
        uuid account_id FK
        string external_tx_id UK
        string pending_transaction_id
        date authorized_date
        date posted_date
        string merchant_name
        string raw_description
        numeric amount "NUMERIC(14,4): +inflow, -outflow"
        string currency
        boolean is_pending
        timestamp deleted_at "soft delete for removed tx"
        uuid auto_category_id FK
        uuid user_category_id FK "never overwritten by sync/AI"
        string category_source "PLAID | RULE | AI | USER"
        string cash_flow_type "INCOME | EXPENSE | TRANSFER | INVESTMENT"
        uuid transfer_pair_id FK "self-FK linking paired transfer"
        boolean is_excluded
        text notes
        string plaid_pfc_primary
        string plaid_pfc_detailed
        jsonb ai_enrichment
        jsonb raw_payload
    }

    SECURITIES {
        uuid id PK
        string external_security_id UK "Plaid security_id"
        string ticker_symbol "nullable (cash, options, private funds)"
        string cusip
        string isin
        string name
        string asset_class "EQUITY | ETF | MUTUAL_FUND | CRYPTO | CASH | DERIVATIVE"
        string currency
        numeric close_price "NUMERIC(14,4)"
        date close_price_as_of
    }

    HOLDINGS {
        uuid id PK
        uuid account_id FK "UNIQUE(account_id, security_id)"
        uuid security_id FK
        numeric quantity "NUMERIC(20,8)"
        numeric cost_basis "NUMERIC(14,4), nullable"
        numeric institution_price "NUMERIC(14,4)"
        numeric market_value "NUMERIC(14,4)"
        timestamp updated_at
    }

    HOLDING_SNAPSHOTS {
        uuid id PK
        uuid account_id FK
        uuid security_id FK
        date as_of_date "UNIQUE(account_id, security_id, as_of_date)"
        numeric quantity "NUMERIC(20,8)"
        numeric market_value "NUMERIC(14,4)"
    }

    INVESTMENT_TRANSACTIONS {
        uuid id PK
        uuid account_id FK
        uuid security_id FK "nullable for cash dividends/fees"
        string external_inv_tx_id UK
        date date
        string name
        string inv_type "BUY | SELL | CASH | FEE | TRANSFER | CANCEL"
        string inv_subtype "dividend, interest, buy, sell, etc."
        numeric quantity "NUMERIC(20,8)"
        numeric price "NUMERIC(14,4)"
        numeric fees "NUMERIC(14,4)"
        numeric amount "NUMERIC(14,4): +inflow, -outflow"
        string currency
        jsonb raw_payload
    }

    SYNC_JOBS {
        uuid id PK
        uuid connection_id FK
        string job_type "INITIAL_BACKFILL | DELTA_SYNC | INVESTMENTS_SYNC | MANUAL_REFRESH | PERIODIC_SYNC"
        string status "QUEUED | PROCESSING | COMPLETED | FAILED"
        int records_fetched
        text error_detail
        timestamp started_at
        timestamp completed_at
    }
```

---

## 5. Accounting & Sign Conventions

To prevent sign-inversion bugs across banking, credit cards, and investments, all financial calculations follow strict, unit-tested invariants enforced at ingestion:

1. **Normalized Transaction Signs (`transactions.amount` & `investment_transactions.amount`):**
   - Plaid reports depository/credit outflows as positive and inflows as negative.
   - **Our ingestion boundary inverts Plaid's sign (`amount = -plaid_amount`)** so that across the entire database:
     - **Positive (`+`)** = Cash Inflow (salary, refund, dividend, interest, credit card payment received).
     - **Negative (`-`)** = Cash Outflow (groceries, rent, dining, credit card payment sent).
   - Raw upstream values remain preserved verbatim in `raw_payload`.
2. **Account Balance Signs (`accounts.current_balance` & `account_balance_snapshots`):**
   - `DEPOSITORY` and `INVESTMENT` balances are stored as positive asset values.
   - `CREDIT` and `LOAN` balances are stored as positive liability values (matching Plaid's convention).
3. **Core Cash Flow & Net Worth Formulas (Encapsulated in Domain Service):**
   - **Net Worth at Date $t$** (computed from `account_balance_snapshots` for historical curves):
     $$\text{Net Worth}(t) = \sum_{\text{Asset}} \text{Balance}(t) - \sum_{\text{Liability}} \text{Balance}(t)$$
   - **Net Cash Flow** (excluding `cash_flow_type = 'TRANSFER'` and `is_excluded = true`):
     $$\text{Net Cash Flow} = \sum \text{Inflows (Income + Dividends/Interest)} + \sum \text{Outflows (Negative Expenses)}$$
   - **Savings Rate:**
     $$\text{Savings Rate} = \frac{\text{Net Cash Flow}}{\text{Total Inflows}} \times 100\%$$
4. **Effective Category Resolution:**
   - Queries always resolve `COALESCE(user_category_id, auto_category_id)`. Syncs and AI enrichment jobs may update `auto_category_id`, but **never** overwrite `user_category_id`, `notes`, or `is_excluded`.

---

## 6. Extensibility to Brokerage & Investments

Investment accounts are tracked via **Plaid Investments** (daily EOD snapshots + investment activity ledger):

1. **Holdings & Portfolio History:**
   - `/investments/holdings/get` refreshes current `holdings` (diffing against prior rows to zero/remove closed positions) and writes daily `holding_snapshots` + `account_balance_snapshots`.
   - `cost_basis` is nullable (401(k)s and transferred lots often lack cost basis from Plaid); UI gracefully displays `N/A` for unrealized gain when `cost_basis IS NULL`.
2. **Investment Cash Flow Accounting:**
   - `DIVIDEND` / `INTEREST` (`inv_type = 'CASH'`) $\rightarrow$ Counted as **Passive Income Inflow** in household cash flow.
   - `BUY` / `SELL` / `TRANSFER` $\rightarrow$ Classified as **Capital Asset Swaps / Transfers** (excluded from living expenses so investing $1,000 into an ETF doesn't look like spending).
   - `FEE` $\rightarrow$ Classified as **Investment Expense**.

---

## 7. Muse-Style AI Agent Architecture (Phase 4B)

Following the design principles of proactive assistants like Muse, the AI agent acts as an embedded financial copilot with **Generative UI**:

```mermaid
flowchart TD
    UserQuery["User: 'Why was my spending high last week?'"] --> AgentUI["Next.js Muse Canvas (Vercel AI SDK)"]
    AgentUI -->|SSE Data Stream Protocol| AgentEngine["FastAPI Agent Orchestrator"]

    subgraph Tools["Household-Scoped Tool Registry"]
        T1["query_transactions(household_id, filter, date_range)"]
        T2["calculate_cash_flow(household_id, interval)"]
        T3["trigger_bank_link(product)"]
        T4["generate_chart_spec(chart_type, series)"]
        T5["suggest_category_override(tx_id, category_id)"]
    end

    AgentEngine --> Tools
    Tools --> LedgerDB[("PostgreSQL (Strictly Scoped to household_id)")]
    AgentEngine -->|Streams Text + Structured Chart/Action Payloads| AgentUI
    AgentUI --> GenerativeComponent["Interactive React Chart / Link Action Card"]
```

### Key Architectural Guardrails:
1. **Protocol Bridge:** FastAPI executes LLM reasoning and SQL/analytics tools in Python, streaming responses over SSE in the **Vercel AI SDK Data Stream Protocol** so Next.js renders inline charts and action buttons natively.
2. **Strict Tenant Enforcement:** `household_id` is injected server-side from the authenticated session into every tool execution—never supplied by the LLM.
3. **Human-in-the-Loop Mutations:** Any write action (re-categorizing transactions, triggering bank link) renders an explicit confirmation card before persisting.
4. **PII Redaction:** Raw transaction strings are scrubbed of account numbers and personal identifiers before being sent to external LLM endpoints.
