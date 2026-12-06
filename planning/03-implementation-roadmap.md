# 03 - Implementation Roadmap & Milestones

## 1. Repository Layout & Local Dev Environment

Before Phase 1 coding begins, we scaffold a clean monorepo:

```text
personal_ledger/
├── apps/
│   ├── web/                  # Next.js 15 (React 19, TypeScript, Tailwind, Shadcn UI)
│   │   └── src/lib/api/      # Auto-generated typed client via openapi-typescript
│   └── api/                  # FastAPI (Python 3.12+, SQLAlchemy 2.0 async, Alembic, ARQ)
│       ├── app/
│       │   ├── api/          # REST, SSE & Plaid webhook routes
│       │   ├── core/         # Config, Argon2id auth, TokenCipher (LocalAesGcm / KMS)
│       │   ├── domain/       # Cash flow math, transfer pairing, sign normalization
│       │   ├── models/       # SQLAlchemy 2.0 ORM models
│       │   ├── services/     # PlaidClient, SyncService (shared by API & ARQ)
│       │   └── workers/      # ARQ worker entrypoint & cron schedules
│       └── tests/            # Pytest fixture-based sync & accounting tests
├── planning/                 # Architecture & design specifications
├── docker-compose.yml        # PostgreSQL 16 + Redis 7
└── README.md
```

---

## 2. Project Phases Overview

```mermaid
gantt
    title Personal Ledger Implementation Roadmap
    dateFormat  YYYY-MM-DD
    section Phase 1: Core POC
    Monorepo, Docker, Auth & Full v1 Schema  :p1_1, 2026-11-24, 5d
    Plaid Link Modal & Encrypted Token Flow  :p1_2, after p1_1, 5d
    SyncService (BG Task) & Transaction UI   :p1_3, after p1_2, 4d

    section Phase 2: Async Ingestion & Reliability
    ARQ Worker, Sync Lock & Dirty Coalescing :p2_1, after p1_3, 5d
    ES256 Webhooks & Redis Pub/Sub SSE UI    :p2_2, after p2_1, 5d
    Fixture Test Suite & /item/remove Flow   :p2_3, after p2_2, 4d

    section Phase 3: Cash Flow & Visualizations
    PFCv2 Rules, Transfer Pairing & CashFlow :p3_1, after p2_3, 6d
    Interactive Sankey & Net Worth Charts    :p3_2, after p3_1, 7d
    PII-Redacted LLM Fallback Categorizer    :p3_3, after p3_2, 5d

    section Phase 4A: Investments & Portfolio
    Plaid Investments Holdings & Snapshots   :p4a_1, after p3_3, 6d
    Investment Tx, Dividends & CSV Fallback  :p4a_2, after p4a_1, 5d

    section Phase 4B: Muse AI Copilot
    FastAPI Agent Tools & Household Scoping  :p4b_1, after p4a_2, 6d
    Vercel AI SDK Streaming & Generative UI  :p4b_2, after p4b_1, 7d
```

---

## 3. Detailed Milestone Deliverables

### Milestone 1: Core Foundation & POC (Weeks 1–2)
* **Goal:** A user can register/log in, click "Connect Bank", link a Plaid Sandbox account via modal, run an initial sync, and view balances and searchable normalized transactions in a clean web UI.
* **Deliverables:**
  - [ ] Monorepo scaffold (`apps/web`, `apps/api`) + `docker-compose.yml` (PostgreSQL 16 + Redis 7).
  - [ ] FastAPI built-in email/password auth (Argon2id + HttpOnly SameSite=Lax cookies) proxied via Next.js `/api/*` BFF, automatically creating a default `Household` on signup.
  - [ ] Full v1 SQLAlchemy 2.0 (async) models & Alembic migrations (`households`, `users`, `institution_connections`, `accounts`, `account_balance_snapshots`, `categories`, `transactions`, `securities`, `holdings`, `holding_snapshots`, `investment_transactions`, `sync_jobs`).
  - [ ] `TokenCipher` abstraction with `LocalAesGcmCipher` (32-byte `.env` key, `AAD = connection_id`).
  - [ ] `POST /api/institutions/link-token` (`products=["transactions"]`, `optional_products=["investments"]`) and `POST /api/institutions/exchange-token`.
  - [ ] Reusable `SyncService` invoked via FastAPI `BackgroundTasks` / manual "Sync Now" button (cleanly decouples sync business logic so Phase 2 simply moves invocation to ARQ).
  - [ ] OpenAPI $\rightarrow$ TypeScript client generation (`openapi-typescript`), `react-plaid-link` modal, and TanStack Table view for accounts and transactions.

### Milestone 2: Async Ingestion, Backfill & Test Harness (Weeks 3–4)
* **Goal:** Production-grade background ingestion capable of backfilling 24 months asynchronously with live progress, cryptographic webhook verification, and deterministic accounting tests.
* **Deliverables:**
  - [ ] Dedicated ARQ worker process (`arq worker`) backed by Redis 7 with built-in weekly/daily cron schedules.
  - [ ] Atomic `/transactions/sync` loop: commit `added`/`modified`/`removed`, updated balances, daily `account_balance_snapshots`, and `next_cursor` **only after `has_more == False`**, with bounded exponential retries on `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`.
  - [ ] Plaid **ES256 JWT / JWKS** webhook verifier (`Plaid-Verification` header + cached `/webhook_verification_key/get` + raw-body SHA-256) tested locally via `ngrok`/Cloudflare Tunnel and `/sandbox/item/fire_webhook`.
  - [ ] Redis `sync_lock` (300s TTL + renewal) + `sync_dirty` webhook coalescing + Redis Pub/Sub & `sync_state` key bridging ARQ progress to FastAPI SSE (`: ping\n\n` heartbeats, `X-Accel-Buffering: no`).
  - [ ] Pending $\rightarrow$ posted reconciliation preserving `user_category_id`, `notes`, and `is_excluded`.
  - [ ] Disconnect endpoint calling Plaid `POST /item/remove` + Update Mode flow for `ITEM_LOGIN_REQUIRED`.
  - [ ] **Fixture-based pytest suite:** Unit/integration tests for sign normalization, mutation-during-pagination recovery, pending $\rightarrow$ posted transitions, transfer pairing, and cash-flow math invariants.

### Milestone 3: Cash Flow Analytics & Interactive Visualizations (Weeks 5–7)
* **Goal:** Turn raw bank data into interactive household cash flow and net worth intelligence.
* **Deliverables:**
  - [ ] Internal transfer pairing engine ($\pm 5$ business day window, exact magnitude, opposite sign, distinct household accounts).
  - [ ] Tier-1 Categorization: Plaid `personal_finance_category` (PFCv2) mapping + deterministic merchant rules.
  - [ ] Tier-2 Categorization: PII-scrubbed batch LLM fallback only for `UNCATEGORIZED` / ambiguous merchants (respecting manual user overrides).
  - [ ] Interactive Cash Flow Sankey Diagram (Income $\rightarrow$ Fixed Bills / Variable Spending / Savings) and monthly savings rate / burn rate cards.
  - [ ] Historical Net Worth chart powered by `account_balance_snapshots`.
  - [ ] Manual transaction category/exclusion editing UI (`category_source = 'USER'`).

### Milestone 4A: Plaid Investments & Portfolio Tracking (Weeks 8–9)
* **Goal:** Extend the ledger to brokerage, retirement, and crypto accounts with daily EOD valuations and passive dividend cash flow.
* **Deliverables:**
  - [ ] Brokerage Link flow (`products=["investments"]`, `optional_products=["transactions"]`).
  - [ ] ARQ `INVESTMENTS_SYNC` worker & post-market-close daily cron calling `/investments/holdings/get` (snapshot diffing closed positions + writing `holding_snapshots` & `account_balance_snapshots`).
  - [ ] `/investments/transactions/get` ingestion (24-month chunked backfill + 30-day rolling incremental lookback) and `HOLDINGS`/`INVESTMENTS_TRANSACTIONS` webhook handlers.
  - [ ] Dividend & interest income aggregation into household cash flow (excluding buy/sell capital swaps from expenses).
  - [ ] Portfolio allocation & net worth view (gracefully handling `cost_basis IS NULL` on 401(k) accounts) + simple CSV/manual fallback for restricted institutions (e.g., Fidelity/Akoya).

### Milestone 4B: Muse-Style AI Copilot & Generative UI (Weeks 10–11)
* **Goal:** Introduce a proactive conversational assistant that guides onboarding, explains spending shifts, and renders interactive charts inline.
* **Deliverables:**
  - [ ] FastAPI Agent Orchestrator with strictly `household_id`-scoped tool registry (`query_transactions`, `calculate_cash_flow`, `trigger_bank_link`, `generate_chart_spec`, `suggest_category_override`).
  - [ ] SSE streaming endpoint speaking the **Vercel AI SDK Data Stream Protocol** to Next.js.
  - [ ] Muse Onboarding Walkthrough (detects 0 accounts, guides bank linking, summarizes first backfill automatically).
  - [ ] Generative UI rendering interactive Recharts/Sankey widgets and confirmation cards inside the agent canvas.

---

## 4. Parallel Operational Track: Plaid Trial & Production Readiness

To avoid delays when transitioning from Plaid Sandbox to real personal/family accounts:
* **Week 1:** Register for a Plaid developer account and verify Sandbox keys immediately.
* **Weeks 2–4 (Parallel):** Apply for Plaid's **Free Trial / Pay-as-you-go Production access** (10 free live Items). Production OAuth institutions (Chase, Bank of America, Charles Schwab, Capital One) require completing Plaid's production questionnaire, privacy policy URL, and OAuth redirect URI registration—starting this early prevents an administrative blocker after Phase 2 completes.

---

## 5. Finalized Technology Stack

| Layer | Locked-In Technology | Justification |
| :--- | :--- | :--- |
| **Frontend & BFF** | **Next.js 15 (React 19, TypeScript)** | App Router, same-origin BFF proxy for HttpOnly cookie/SSE auth, Vercel AI SDK compatibility. |
| **Styling & Tables** | **TailwindCSS + Shadcn UI + TanStack Table** | Modern composable dashboard UI + virtualized scrolling for 10,000+ transactions. |
| **Visualizations** | **Recharts + D3-Sankey** | Interactive Cash Flow Sankey diagrams, Net Worth time series, and category breakdowns. |
| **Backend API** | **FastAPI (Python 3.12+) + Pydantic v2** | High async I/O throughput, Rust-backed validation, native Pandas/AI ecosystem, auto OpenAPI. |
| **ORM & Migrations** | **SQLAlchemy 2.0 (async/asyncpg) + Alembic** | Production-grade async PostgreSQL driver and version-controlled schema migrations. |
| **Queue & Workers** | **ARQ (Async Redis Queue) + Redis 7** | Pure Python asyncio worker process sharing FastAPI's models/services + Redis Pub/Sub for SSE. |
| **Database** | **PostgreSQL 16** | ACID transactions, fixed-precision `NUMERIC`, SQL window functions, and `JSONB`. |
| **Aggregator** | **Plaid Exclusively (Transactions + Investments)** | Single unified Link UX, `/transactions/sync` CDC cursors, EOD brokerage holdings & dividends. |

---

## 6. Definition of Done (DoD) for Phase 1 POC

Phase 1 is complete when:
1. `docker-compose up` starts PostgreSQL 16 and Redis 7 cleanly, and Alembic applies the full v1 migration with zero errors.
2. A user registers/logs in via Next.js $\rightarrow$ FastAPI HttpOnly cookie session.
3. The user clicks "Connect Bank", links a Plaid Sandbox institution via `react-plaid-link`, and the backend encrypts and persists the access token via `LocalAesGcmCipher`.
4. `SyncService` pulls Sandbox transactions, normalizes signs (`+` inflow / `-` outflow), stores accounts & daily balance snapshots, and displays them in a responsive, searchable transaction table.
5. `openapi-typescript` generates a clean typed client with zero TypeScript build errors.
