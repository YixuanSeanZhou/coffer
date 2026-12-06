# Coffer — Self-Hosted Personal Finance & Cash Flow Intelligence

An open-source, self-hosted, encrypted personal finance platform built for full data ownership: multi-currency cash flow Sankey diagrams, interactive drill-downs, investment portfolio analytics, net worth trajectories, and optional AI-powered financial Q&A.

Runs **100% locally via Docker Compose** with **Bring-Your-Own-Keys (BYOK)** — configure your own Plaid and Google Gemini credentials directly inside the app (encrypted at rest with `AES-256-GCM` in PostgreSQL), or run completely offline for **`$0` forever** using the built-in CSV statement importer.

---

## Key Features

- **Isolated Multi-Currency Ledgers (`/ledgers/USD`, `/ledgers/CAD`, ...):** Dynamically discovers every currency across your accounts (e.g., US + Canada cross-border finances) with zero lossy FX mixing.
- **Interactive Cash Flow Sankey + Slide-Over Drill-Down:** Trace income streams into Fixed Expenses, Variable Expenses, Investments (`Brokerage Contribution`), and Net Savings. Click any bar or ribbon to inspect, search, recategorize, or exclude transactions inline.
- **Smart Accounting & Transfer Pairing:** Automatically cancels same-currency credit card payments and checking↔savings transfers while keeping cross-currency wires and checking→brokerage investment contributions visible.
- **Investment Portfolio Analytics (`/investments`):** Account & asset-class cross-filtering, dedicated `Retirement (401k / IRA)` and `CDs & Term Deposits` buckets, ETF economic sub-classification (`Cash & T-Bill ETFs` like `SGOV`, `Bond ETFs`, `Gold/Commodity ETFs`, `Crypto`, `Equity ETFs`), cost basis, and trailing 12-month dividends/interest.
- **Time-Scaled Net Worth Trajectory (`/net-worth`):** 30D / 90D / YTD / 12M / 24M balance sheet history with automatic historical balance reconstruction across banking and brokerage accounts.
- **`$0` CSV Statement & Holdings Importer (`/imports`):** Presets for Vanguard (Retail + Workplace 401(k) `OfxDownload.csv` holdings & transactions), Fidelity (History + Positions + Credit Card), Apple Card, Chase, American Express, Citi, Bank of America, TD Canada Trust (EasyWeb headerless & headered), and generic CSVs with SHA-256 deduplication.
- **Optional Muse AI Financial Companion:** Grounded in your live household ledger via Google Gemini function calling with deterministic PII scrubbing before every external call.
- **Encrypted Self-Hosted Setup UI (`/setup`):** Step-by-step onboarding, cost transparency breakdown, encrypted DB storage for Plaid & Gemini keys, and live connection testers.

---

## Quickstart (3 Commands)

> **Using an AI coding agent?** Hand [`AGENT.md`](AGENT.md) to Claude Code, Cursor, Antigravity, Codex, or Gemini CLI and ask it to walk you through setup!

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

---

## Cost Breakdown (What Is Free vs. Paid)

| Component | Free Path (`$0`) | When It Could Cost Money | Needed? |
| :--- | :--- | :--- | :--- |
| **Docker Stack (Local)** | `$0` forever on your Mac/Linux machine | Only if hosted on a paid cloud VPS | Required |
| **CSV Statement Importer** | `$0` forever · unlimited imports | Never | Optional (`$0` alternative to Plaid) |
| **Plaid (Live Bank Sync)** | Mock (`$0`), Sandbox (`$0`), **Limited Production** (`$0`, ~200 live calls for personal use, 1–3 day dashboard approval) | **Full Production is PAID** (commercial monthly/per-Item billing — do not upgrade unless you intend to pay Plaid) | Optional |
| **Google Gemini API (AI Chat)** | `$0` Free Tier via [Google AI Studio](https://aistudio.google.com/apikey) | Paid only if you enable Cloud billing for strict ZDR (~`$0.10–$0.50/mo`) | Optional |
| **ngrok / Cloudflare Tunnel** | `$0` (ngrok includes 1 permanent free static domain) | Paid only if upgrading ngrok tiers | Only for Plaid OAuth banks (Chase, Citi, Fidelity, TD, Wealthfront) |
| **Google OAuth Sign-In** | `$0` (hidden by default behind `ENABLE_GOOGLE_AUTH=true`) | Never | Optional |

### Required First for Real OAuth Banks: Free Permanent HTTPS Domain
Most US/CA banks (Chase, Citi, Fidelity, TD, Wealthfront, BofA, Capital One) use Plaid OAuth, which **rejects `http://localhost:3000`** and requires a stable `https://` Redirect URI registered in Plaid Dashboard. Claim your **1 free permanent static domain** at [dashboard.ngrok.com](https://dashboard.ngrok.com), set `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` in `.env`, and run:

```bash
docker compose --profile tunnel up -d
```

Then register `https://<NGROK_DOMAIN>/oauth-callback` in Plaid Dashboard → **Team Settings → API → Allowed redirect URIs** and paste your Plaid keys into `/setup`. *(Skip this completely if using `$0` CSV Import or Mock/Sandbox mode.)*

---

## Tech Stack

- **Frontend / BFF:** Next.js 15 (React 19, TypeScript), TailwindCSS, Recharts, D3-Sankey, `react-plaid-link`
- **Backend API:** FastAPI (Python 3.11+), SQLAlchemy 2.0 (async/asyncpg), Alembic, Pydantic v2, Argon2id + HttpOnly JWT sessions
- **Background Workers:** ARQ + Redis 7 (distributed sync locks, institution rate limiting, SSE progress streaming)
- **Database:** PostgreSQL 16 (fixed-precision `NUMERIC(14,4)` / `NUMERIC(20,8)`, `JSONB`)
- **Security:** AES-256-GCM envelope encryption (`TokenCipher` with household-scoped AAD) for Plaid access tokens and stored API keys; Plaid ES256 JWT/JWKS webhook verification; deterministic PII redaction before LLM calls.

---

## Architecture & Docs

- [`AGENT.md`](AGENT.md) — Step-by-step AI-agent setup & troubleshooting playbook
- [`planning/01-system-design.md`](planning/01-system-design.md) — System architecture & database schema
- [`planning/02-bank-integration-and-ingestion.md`](planning/02-bank-integration-and-ingestion.md) — Plaid sync, encryption & webhook security
- [`planning/03-implementation-roadmap.md`](planning/03-implementation-roadmap.md) — Monorepo structure & milestones

---

## License

Released under the [MIT License](LICENSE).
