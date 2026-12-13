# Coffer

**Your self-hosted, encrypted personal finance coffer — own your database, own your API keys, zero SaaS subscription.**

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![Docker Compose](https://img.shields.io/badge/Deploy-Docker%20Compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)
[![Encryption](https://img.shields.io/badge/Secrets-AES--256--GCM-10B981)](#security--privacy-architecture)
[![Cost](https://img.shields.io/badge/Self--Hosted-%240%20Forever-10B981)](#transparent-cost-breakdown)
[![AI Setup](https://img.shields.io/badge/AI%20Agent%20Setup-AGENT.md-8B5CF6)](AGENT.md)

Coffer is an open-source, self-hosted personal money management & cash-flow intelligence platform built for people who want **Monarch/Copilot-grade analytics** without handing their financial history to a third-party SaaS or paying `$100/yr` forever.

Run it **100% locally via Docker Compose** for **`$0` forever** using the guided CSV & 401(k) holdings importer, or connect live US & Canadian banks via **Bring-Your-Own-Keys (BYOK)** Plaid & Google Gemini credentials stored encrypted at rest in your own PostgreSQL database.

![Coffer Overview Dashboard & Cash Flow Sankey](docs/screenshots/dashboard-sankey.png)

---

## Why Coffer?

| | Commercial SaaS (Monarch / Copilot / Mint) | **Coffer (Self-Hosted)** |
| :--- | :--- | :--- |
| **Data Ownership** | Stored on vendor cloud; subject to shutdowns & policy changes | **100% yours** — local PostgreSQL 16 on your machine or VPS |
| **Recurring Subscription** | `$95–$120/year` forever | **`$0` forever** (offline CSV / Mock / Plaid Limited Prod / Gemini Free Tier) |
| **API Keys & Bank Tokens** | Held by vendor | **BYOK**, encrypted per household with `AES-256-GCM` + AAD |
| **Cross-Border Finances** | Often broken or mixed with lossy FX conversion | **Native isolated multi-currency ledgers** (`/ledgers/USD`, `/ledgers/CAD`, ...) |
| **Investment & 401(k) Depth** | Basic totals | Dedicated **Retirement (401k/IRA)**, **CDs**, **ETF sub-classes** (`SGOV`, Bond, Gold, Crypto, Equity) + **Vanguard 401(k) / Fidelity Positions CSV** |
| **Setup Friction** | Account signup + credit card | **3 Docker commands** — or hand [`AGENT.md`](AGENT.md) to your AI coding agent |

---

## Product Tour & Highlights

### 1. Interactive Cash Flow Sankey + Slide-Over Drill-Down
Trace every dollar of income into **Fixed Expenses**, **Variable Spending**, **Brokerage Investments**, and **Net Savings**. Click any bar or ribbon to open the slide-over ledger drawer — search merchants, recategorize transactions inline, or exclude one-off items without leaving the chart.

- **Smart Transfer Pairing:** Automatically cancels same-currency credit card autopayments and checking ↔ savings moves so your spending is never double-counted, while keeping cross-currency wires and checking → brokerage contributions visible.
- **Exact Fixed-Precision Accounting:** All amounts are stored as `NUMERIC(14,4)` / `NUMERIC(20,8)` (`Decimal` end-to-end — zero floating-point drift).

![Interactive Sankey Drill-Down Drawer](docs/screenshots/sankey-drilldown.png)

---

### 2. Investment Portfolio Analytics, Retirement Separation & CDs
A dedicated `/investments` view built for real portfolios across multiple brokerages, employer 401(k)s, and fixed-income CDs:

- **Interactive Cross-Filtering:** Click any account card or asset-class slice to scope KPIs, holdings, and investment activity instantly.
- **Locked vs. Liquid Separation:** Keeps **Retirement (401k / IRA)** and **CDs & Term Deposits** cleanly separated from liquid cash runway and taxable brokerage positions.
- **Economic ETF Sub-Classification:** Distinguishes Cash/T-Bill ETFs (`SGOV`, `BIL`, `SHV`), Bond ETFs, Gold/Commodity ETFs, Crypto, and Equity ETFs — plus tracks trailing 12-month dividends & interest.

![Investment Portfolio & Asset Allocation](docs/screenshots/investments-portfolio.png)

---

### 3. Time-Scaled Net Worth Trajectory
Track Assets, Liabilities, and Net Worth across `30D`, `90D`, `YTD`, `12M`, and `24M / All` on an evenly spaced calendar time axis. Coffer automatically reconstructs historical balance snapshots from transaction history and keeps checking → brokerage contributions net-worth-neutral so your wealth curve never shows fake dips.

![Time-Scaled Net Worth Trajectory](docs/screenshots/net-worth-trajectory.png)

---

### 4. `$0` Guided CSV Statement & 401(k) Holdings Importer
Never want to connect Plaid — or want to import accounts Plaid doesn't support (like **Apple Card** or **Vanguard Workplace 401(k)**)?

- **9 Built-In Bank Presets with Step-by-Step Export Guides:** Vanguard (Retail + Workplace 401(k) `OfxDownload.csv` — parses **both Holdings and Transactions**, including unquoted commas in employer plan names), Fidelity (History + Positions CSV with Cost Basis + Elan Visa), Apple Card (auto sign inversion + unpaid balance derivation), Chase, American Express, Citi, Bank of America (Checking + Credit Card), TD Canada Trust EasyWeb (headerless & headered CAD CSVs), and Generic auto-detect.
- **Safe Re-Uploads:** Deterministic SHA-256 row fingerprinting automatically skips duplicates across overlapping monthly statements.

![Guided CSV Statement & 401(k) Holdings Importer](docs/screenshots/csv-importer.png)

---

### 5. Transparent Cost Guide & Encrypted BYOK Setup (`/setup`)
No hidden paywalls, no shared maintainer keys, and no surprises. Coffer ships with a built-in `/setup` onboarding page that explains upfront what is `$0` forever vs. what third-party services can charge, generates your exact Plaid OAuth Redirect & Webhook URLs, encrypts your keys per household in PostgreSQL, and tests your connections live.

- **Optional Coffer AI Financial Companion:** Ask natural-language questions grounded in your live ledger via Google Gemini function calling — with deterministic PII scrubbing before every external LLM call.

![Transparent Cost Breakdown & Self-Hosted Setup](docs/screenshots/setup-cost-guide.png)

---

## Quickstart (3 Commands)

> **Prefer AI-assisted setup?** Hand [`AGENT.md`](AGENT.md) to **Claude Code, Cursor, Antigravity, Codex, or Gemini CLI** and say:
> *"Read `AGENT.md` and help me set up and run Coffer locally."*

```bash
# 1. Clone and create your local environment file
git clone https://github.com/YixuanSeanZhou/coffer.git
cd coffer
cp .env.example .env

# 2. Replace SESSION_SECRET and TOKEN_ENCRYPTION_KEY in .env with random 64-char hex keys:
#    openssl rand -hex 32

# 3. Launch PostgreSQL, Redis, FastAPI, ARQ Worker, and Next.js
docker compose up -d --build
```

Then open:
- **Setup & Cost Guide:** `http://localhost:3000/setup`
- **Create Your Local Account:** `http://localhost:3000/register`

*(Want to explore immediately with zero API keys? Select **Mock Mode** in `/setup` and connect synthetic Chase + Vanguard accounts in 10 seconds.)*

---

## Transparent Cost Breakdown

| Component | Free Path (`$0`) | When It Could Cost Money | Needed? |
| :--- | :--- | :--- | :--- |
| **Coffer + Postgres + Redis (Docker)** | `$0` forever on your Mac/Linux machine | Only if hosted on a paid cloud VPS (`$4–$6/mo`) | **Required** |
| **CSV & 401(k) Holdings Importer** | `$0` forever · unlimited imports | Never | Optional (`$0` alternative to Plaid) |
| **Plaid (Live Bank Sync)** | Mock (`$0`), Sandbox (`$0`), **Limited Production** (`$0`, ~200 live calls for personal use, 1–3 day dashboard approval) | **Full Production is PAID** (commercial monthly/per-Item billing — do not upgrade unless you intend to pay Plaid) | Optional |
| **Google Gemini API (Coffer AI)** | `$0` Free Tier via [Google AI Studio](https://aistudio.google.com/apikey) | Paid only if you attach Cloud billing for strict ZDR (~`$0.10–$0.50/mo`) | Optional |
| **ngrok / Cloudflare Tunnel** | `$0` (ngrok includes 1 permanent free static domain) | Paid only if upgrading ngrok tiers | Only for Plaid OAuth banks (Chase, Citi, Fidelity, TD, Wealthfront) |
| **Google OAuth Sign-In** | `$0` (hidden by default behind `ENABLE_GOOGLE_AUTH=true`) | Never | Optional |

### Connecting Real OAuth Banks: Claim Your Free Permanent HTTPS Domain First
Most US/CA banks (Chase, Citi, Fidelity, TD, Wealthfront, BofA, Capital One) use Plaid OAuth, which **rejects `http://localhost:3000`** and requires a stable `https://` Redirect URI registered in Plaid Dashboard. Claim your **1 free permanent static domain** at [dashboard.ngrok.com](https://dashboard.ngrok.com), set `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` in `.env`, and run:

```bash
docker compose --profile tunnel up -d
```

Then register `https://<NGROK_DOMAIN>/oauth-callback` in Plaid Dashboard → **Team Settings → API → Allowed redirect URIs** and save your keys in `/setup`. *(Skip this completely if using `$0` CSV Import or Mock/Sandbox mode.)*

---

## Security & Privacy Architecture

- **Envelope Encryption at Rest:** Plaid access tokens and household-configured API keys (Plaid secret, Gemini key) are encrypted with **AES-256-GCM** (`TokenCipher`) bound to household-scoped Additional Authenticated Data (AAD). Raw secrets are never returned by API endpoints.
- **Zero Credential Leakage Across Households:** Server `.env` values are never prefilled into other households' `/setup` forms.
- **Strong Local Authentication:** Argon2id password hashing + HttpOnly, SameSite JWT session cookies; optional Google OAuth 2.0 (PKCE) gated behind `ENABLE_GOOGLE_AUTH=true`.
- **Verified Webhooks:** Plaid webhook payloads are verified using ES256 JWT signatures against Plaid's JWKS keys plus SHA-256 body hash & replay checks.
- **Deterministic LLM PII Redaction:** Before sending context to Gemini, Coffer scrubs SSNs, emails, phone numbers, card/account numbers, and personal ACH names.

---

## Tech Stack

- **Frontend / BFF:** Next.js 15 (React 19, TypeScript), TailwindCSS, Recharts, D3-Sankey, `react-plaid-link`
- **Backend API:** FastAPI (Python 3.11+), SQLAlchemy 2.0 (`asyncpg`), Alembic, Pydantic v2, **90 passing automated tests (`pytest`)**
- **Background Workers:** ARQ + Redis 7 (distributed sync locks, institution rate limiting, SSE real-time sync progress)
- **Database:** PostgreSQL 16 (`NUMERIC(14,4)` / `NUMERIC(20,8)`, `JSONB`, full tenant isolation by `household_id`)

---

## Documentation

- [`AGENT.md`](AGENT.md) — Step-by-step AI-agent setup & troubleshooting playbook
- [`planning/01-system-design.md`](planning/01-system-design.md) — System architecture & database schema
- [`planning/02-bank-integration-and-ingestion.md`](planning/02-bank-integration-and-ingestion.md) — Plaid sync, encryption & webhook security
- [`planning/03-implementation-roadmap.md`](planning/03-implementation-roadmap.md) — Monorepo structure & milestones

---

## License

Released under the [MIT License](LICENSE).
