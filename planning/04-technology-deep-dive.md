# 04 - Technology Evaluation & Deep Dive

This document provides an exhaustive architectural and commercial justification for the technology choices made across the Personal Ledger platform.

---

## 1. Frontend: Why Next.js (React 19, TypeScript)?

### Core Justifications
1. **Financial Ecosystem & Visualization Libraries:**
   * React possesses the most mature and robust financial visualization ecosystem in the industry.
   * **Recharts & D3-Sankey:** Essential for rendering interactive Cash Flow Sankey diagrams (Income $\rightarrow$ Inflows $\rightarrow$ Fixed Bills $\rightarrow$ Variable Spending $\rightarrow$ Net Savings), customizable balance area charts, and multi-tier category sunbursts.
   * **TanStack Table (React Table):** Provides virtualization and column filtering/sorting capable of smoothly rendering 10,000+ historical transactions without browser lag.
2. **TypeScript for Strict Financial Type Safety:**
   * In a personal ledger, floating-point inaccuracies or ambiguous string numbers create catastrophic accounting bugs.
   * TypeScript enforces strict types for money (e.g., integer cents, `Decimal.js` instances, currency codes, and transaction status enums like `PENDING`, `POSTED`, `MUTATED`).
3. **App Router, Same-Origin BFF & Streaming Server-Sent Events (SSE):**
   * Next.js App Router proxies `/api/*` requests to FastAPI on the same origin, allowing **HttpOnly cookies** to authenticate both REST calls and native browser `EventSource` SSE streams during historical backfills without client-side polling or exposing tokens to JS.
4. **Muse Agent Integration (Generative UI):**
   * Next.js pairs natively with the **Vercel AI SDK** on the client. FastAPI hosts the Python LLM/tool orchestrator and streams structured events over SSE using the Vercel AI SDK Data Stream Protocol so Next.js renders **interactive React charts and action cards directly inside the chat stream**.
5. **Official Aggregator SDKs:**
   * Plaid provides first-party React components (`react-plaid-link`) that handle the iframe overlay, mobile responsive redirects, and OAuth popups seamlessly.

### Alternatives Evaluated
* **Vite + React SPA:** Lacks built-in streaming server components and unified API proxy routing for edge-handling aggregator webhooks.
* **Svelte / Vue:** Cleaner syntax, but significantly smaller financial visualization ecosystem and lack of first-party aggregator SDK maintenance.

---

## 2. Backend: Why FastAPI (Python)?

### Core Justifications
1. **Native Python Ecosystem for AI, Data Science & Financial Analytics:**
   * The Personal Ledger roadmap includes:
     - Automated transaction categorization (using ML classifiers / LLMs).
     - Cash flow forecasting, burn rate calculation, and anomaly detection.
     - Autonomous **Muse-style agent** tool calling (LangChain, LlamaIndex, Google GenAI SDK).
   * Python is the uncontested leader for AI and data manipulation (`Pandas`, `NumPy`, `Polars`). Running the backend in Python allows the core API to execute data analysis directly in-memory without cross-service network overhead.
2. **High-Throughput Asynchronous Architecture (Starlette + Uvicorn):**
   * Built entirely around Python's `asyncio`. Banking integrations are heavily I/O-bound (making concurrent external calls to Plaid APIs, listening to webhooks, handling SSE streams). FastAPI handles thousands of concurrent long-lived connections with minimal memory overhead.
3. **Pydantic V2 (Rust-Powered Data Validation):**
   * Financial payloads from external aggregators can be messy, with nested metadata and varying optional fields. Pydantic V2 performs strict parsing, coercion, and validation at near C-speeds, ensuring only sanitized data reaches PostgreSQL.
4. **Auto-Generated OpenAPI / Swagger Documentation:**
   * Immediate interactive API testing (`/docs`) accelerates frontend-backend contract development.

### Alternatives Evaluated
* **Node.js (Fastify / NestJS / Express):**
  * *Pros:* Single-language TypeScript stack across frontend and backend.
  * *Cons:* Weak data science and local analytics ecosystem. When building AI agents and custom statistical models, Node teams typically end up spinning up a secondary Python sidecar service anyway, increasing operational complexity.
* **Go (Gin / Fiber):**
  * *Pros:* Blazing execution speed and minimal memory footprint.
  * *Cons:* Slower developer velocity, verbose error handling, and significantly smaller ecosystem for agentic LLM tooling.
* **Django / Django REST Framework:**
  * *Pros:* Batteries-included ORM and admin dashboard.
  * *Cons:* Heavily synchronous legacy architecture. Async support exists but feels retrofitted compared to FastAPI's ground-up async design.

---

## 3. Asynchronous Queue: ARQ (Async Redis Queue) on Redis

### Key Distinction: Queue Frameworks Run ON Redis
**A queue library and Redis are not competitors; the queue library provides job orchestration, while Redis serves as the high-speed in-memory state & messaging engine.**

```mermaid
flowchart LR
    API["FastAPI Process (Uvicorn)"] -->|Enqueue Jobs| Redis[("Redis 7 (Queue + Pub/Sub + State Keys)")]
    Redis -->|Consume Jobs| ARQ["ARQ Worker Process (arq worker)"]
    ARQ -->|PUBLISH sync_progress + SET sync_state| Redis
    Redis -->|Subscribe sync_progress| API
```

* **Process Boundary:** FastAPI (`uvicorn`) and ARQ (`arq worker`) run in **separate OS processes** (and separate containers in prod). They share the same Python codebase, Pydantic schemas, and SQLAlchemy models—**not** an in-memory event loop or DB pool. Live progress from ARQ to browser SSE streams bridges through **Redis Pub/Sub + a latest-state Redis key (`sync_state:{connection_id}`)**.
* **Redis alone** only provides low-level primitives (`LPUSH`/`RPOP`, Pub/Sub, Streams). ARQ adds structured job serialization, retries with deferred backoff, job deduplication by `_job_id`, timeouts, and built-in cron scheduling.
* **What ARQ Does NOT Include (Our Lightweight Mitigations):** ARQ intentionally omits built-in Dead Letter Queues (DLQs) and per-institution rate limiters. We handle terminal failures by persisting them in PostgreSQL (`sync_jobs.error_detail`) and throttle per-bank API bursts with a lightweight Redis sliding-window token bucket.

### Why ARQ Over BullMQ and Celery for Our Stack:
1. **No Node.js Runtime Overhead (Eliminating BullMQ):**
   * BullMQ is exclusively a Node.js library. With a **FastAPI (Python)** backend, choosing BullMQ would force a second runtime/container and duplicate database models purely for background jobs.
   * With ARQ, our API and background workers share the **exact same Python repository, dependencies, Pydantic schemas, and SQLAlchemy 2.0 async models**.
2. **Native Asyncio Architecture (Why ARQ Beats Celery):**
   * **Celery** was designed around synchronous Python, multiprocessing, and threads; running async SQLAlchemy (`asyncpg`) or async `httpx` inside Celery requires clunky `asyncio.run()` bridges.
   * **ARQ (Async Redis Queue)**—created by Samuel Colvin (author of Pydantic)—is **100% native asyncio**, so worker tasks directly `await` async SQLAlchemy queries, Plaid HTTP calls, and Redis Pub/Sub updates cleanly.
3. **Built-in Cron & Scheduled Jobs:**
   * ARQ includes native cron decorators (`cron(hour=21, minute=0)` for daily post-market investment snapshots; weekly balance sync fallbacks) without needing an external Celery Beat service.

---

## 4. Database: Why PostgreSQL? (Why SQL over NoSQL?)

Financial ledgers have unique requirements that make relational SQL non-negotiable.

### 1. ACID Transactions & Ledger Invariants
* In personal finance, data integrity is paramount.
* A bank sync operation involves multiple coordinated mutations:
  1. Upserting 300 new/modified transactions (preserving manual user edits).
  2. Soft-deleting removed transactions and settling pending holds.
  3. Updating account balances and daily `account_balance_snapshots`.
  4. Persisting the final `next_cursor` once `has_more == False`.
* In PostgreSQL, this entire batch is wrapped in a single `BEGIN ... COMMIT` block. If anything fails mid-commit, PostgreSQL rolls back completely. **No orphan records, no phantom balances, no corrupted cursors.**

### 2. Relational Integrity & Cascades
* Strict foreign key constraints enforce household isolation and data hygiene:
  $$\text{Household} \longrightarrow \text{InstitutionConnection} \longrightarrow \text{Account} \longrightarrow \text{Transaction} \longrightarrow \text{Category}$$

### 3. Complex Analytical Queries (Cash Flow & Window Functions)
* Computing financial insights requires multi-dimensional SQL aggregations:
  * Historical Net Worth curves from daily `account_balance_snapshots` (`SUM(asset) - SUM(liability)` grouped by `as_of_date`).
  * Running cash-flow totals using normalized signs (`+` inflow, `-` outflow): `SUM(amount) OVER (PARTITION BY account_id ORDER BY posted_date ASC)` anchored to opening balance snapshots.
  * Month-over-month category variance using `LAG()` window functions.
* Performing these queries in NoSQL requires either fragile aggregation pipelines or loading tens of thousands of JSON documents into application memory.

### 4. PostgreSQL's Superpower: Hybrid Relational + JSONB
* PostgreSQL gives us the best of both worlds:
  * **Strict fixed-precision SQL columns** (`NUMERIC(14,4)` for fiat, `NUMERIC(20,8)` for shares/crypto, `posted_date`, `user_category_id`).
  * **Indexed JSONB columns** (`ai_enrichment`, `raw_payload`) for flexible, schema-less upstream Plaid payloads and LLM classification metadata.

---

## 5. Financial Aggregators: Why Plaid Exclusively (Banks + Investments)

### 5.1 Architecture Simplification: Dropping SnapTrade in Favor of Plaid
Initially, SnapTrade was considered for specialized real-time algorithmic brokerage integration. However, for a **Personal Ledger and Cash Flow webapp**:
* **We are not building a high-frequency day-trading terminal:** A personal ledger tracks monthly budgets, net worth, savings rates, and cash flow.
* **End-of-Day (EOD) Updates are the Industry Standard:** Leading personal finance apps (Monarch Money, Copilot, Empower, YNAB) deliberately use daily EOD snapshots. Daily EOD data eliminates noisy intraday market fluctuations from distorting monthly cash flow and net worth calculations.
* **Massive Cost & Complexity Reduction:**
  * Dropping SnapTrade eliminates a **$100/month flat platform fee** and **$1.00–$2.00/user/month** in usage fees.
  * Eliminates dual-aggregator complexity: the user only sees a single, unified "Plaid Link" modal whether they are linking a Chase checking account, an Amex credit card, or a Vanguard 401(k).
  * Our backend maintains **a single integration pipeline, one webhook endpoint, and one token encryption scheme**.

---

### 5.2 Plaid Capabilities for Both Banking & Investments

#### 1. Plaid Transactions (Banking & Credit Cards):
* Connects to **12,000+ financial institutions** across North America.
* Modern append-only `/transactions/sync` cursor API with explicit `added`, `modified`, and `removed` arrays.
* Up to **24 months of historical transactions** on initial link.

#### 2. Plaid Investments (Brokerages, Retirement & Crypto):
Plaid provides two specialized investment endpoints that completely fulfill our personal ledger requirements:
* **`/investments/holdings/get` (State Snapshot):**
  * `accounts`: Investment accounts (Individual taxable, Roth IRA, 401(k), Crypto).
  * `holdings`: Quantity, institution price, market value, and cost basis for each security.
  * `securities`: Ticker symbol, security name, and asset class (`equity`, `etf`, `mutual_fund`, `cryptocurrency`, `cash`).
* **`/investments/transactions/get` (Activity Ledger):**
  * Provides investment transactions: buys, sells, fees, and critically: **dividends and interest**.
  * Dividends and interest are automatically classified by our cash flow engine as **passive income inflows**, while buys/sells are classified as **internal asset transfers** (capital movement, not living expenses).

---

### 5.3 Plaid Coverage for Major Brokerages

| Brokerage / Platform | Plaid Support Status | Integration Type & Notes |
| :--- | :--- | :--- |
| **Robinhood** | **Supported** | Official direct OAuth integration. Pulls holdings, crypto, and transactions. |
| **Vanguard** | **Supported** | Direct integration. Supports 401(k), IRAs, and taxable brokerage holdings. |
| **Webull** | **Supported** | Direct Plaid connection for account verification and investment tracking. |
| **Coinbase** | **Supported** | Direct retail account connection for cryptocurrency balances and transactions. |
| **Charles Schwab** | **Supported** | Direct OAuth integration across checking, savings, and brokerage accounts. |
| **E*Trade / Morgan Stanley** | **Supported** | Full depository and brokerage connectivity. |
| **Fidelity Investments** | **Restricted (Akoya)** | Fidelity restricts traditional aggregators and requires tokenized access via Akoya. Small/new Plaid apps frequently cannot connect Fidelity without separate Akoya approval; we plan a lightweight **CSV/manual balance import fallback** so Fidelity users are never blocked. |

---

### 5.4 Plaid Pricing Model & Production Onboarding

* **Sandbox Tier:** 100% Free with unlimited mock institutions and simulated error scenarios.
* **Development / Trial Plan:** Free production access for up to **10 live connected Items (logins)** to test real bank data. *Note: connecting major OAuth banks (Chase, BofA, Schwab, Capital One) still requires completing Plaid's Production onboarding & OAuth registration (privacy policy URL, redirect URI, security questionnaire).*
* **Pay-as-you-go Plan:**
  * Billed as a **monthly subscription per active Item (bank login) per enabled product** (Transactions typically **~$0.25 to $0.30/Item/month**; enabling both Transactions and Investments on the same Item is billed per product).
  * **Not billed per transaction or API call:** One Chase login with Checking, Savings, and 2 Credit Cards counts as **1 Transactions Item**, regardless of transaction volume.
  * **Important:** Disconnecting an account in our app must always call Plaid's `/item/remove` so inactive Items stop incurring monthly charges.
  * No monthly minimums or long-term contracts.

---

## 6. Summary: How These Choices Fulfill Our Requirements

1. **Next.js + TypeScript:** Guarantees strict monetary typing, acts as a same-origin BFF for HttpOnly cookie/SSE auth, and powers Sankey charts alongside Generative UI for the Muse agent.
2. **FastAPI (Python):** Delivers high async throughput for Plaid webhooks and SSE while keeping Pandas, cash-flow analytics, and LLM agent tools in one language.
3. **Queue (ARQ on Redis):** Lightweight native-asyncio Python worker process sharing FastAPI's models and services, bridging live backfill progress to FastAPI via Redis Pub/Sub + state keys.
4. **PostgreSQL:** Provides ACID transactional guarantees, fixed-precision `NUMERIC` balances/quantities, daily balance snapshots for Net Worth history, and `JSONB` flexibility.
5. **Plaid Exclusively (Transactions + Investments):** Single unified aggregator for banks, credit cards, and brokerages, eliminating secondary vendor overhead and delivering reliable `/transactions/sync` CDC logs plus daily EOD portfolio and dividend tracking.
