# AGENT.md — AI-Assisted Self-Hosted Setup & Operations Playbook

> **For Users:** Hand this file to your coding agent (Claude Code, Cursor, Antigravity, Codex, Gemini CLI, etc.) and say:
> *"Read `AGENT.md` and help me set up and run Coffer locally."*
>
> **For AI Agents:** Follow this guide step-by-step. Never commit `.env`, never print raw secrets into tracked files or logs, and **never** ask the user to upgrade to a paid Plaid or Google Cloud plan without explicit consent.

---

## 1. What Coffer Is

Coffer is an open-source, self-hosted, encrypted personal finance platform (multi-currency cash flow Sankey diagrams, interactive drill-down, investment portfolio & ETF/CD/401(k) allocation, net worth trajectory, CSV statement & holdings importer, and optional Gemini AI companion).

- **Architecture:** Next.js 15 (`web:3000`) → FastAPI (`api:8000`) → PostgreSQL 16 (`postgres:5432`) + Redis 7 (`redis:6379`) + ARQ background worker (`worker`) + optional ngrok HTTPS tunnel (`tunnel`, profile `tunnel`).
- **BYOK (Bring Your Own Keys):** Users do **not** share any maintainer API keys. Plaid and Google Gemini credentials can be entered directly in the web UI at **`http://localhost:3000/setup`** and are encrypted at rest per household using AES-256-GCM (`TOKEN_ENCRYPTION_KEY`) in PostgreSQL (with `.env` fallback).
- **Auth:** Email + Argon2id password auth works out of the box. Google Sign-In is **hidden by default** (`ENABLE_GOOGLE_AUTH=false`) so self-hosters don't need to register Google OAuth redirect URIs.

---

## 2. Cost Transparency & Guardrails (Explain to User First!)

Before configuring any external provider, summarize this table so the user knows what is `$0` vs. what can incur third-party charges:

| Service | Free Path (`$0`) | Potential Cost Warning | Required? |
| :--- | :--- | :--- | :--- |
| **Docker Stack (App + Postgres + Redis)** | `$0` forever locally | Cloud VPS only (`$4–$6/mo`) | **Yes** |
| **CSV Statement Import** | `$0` forever, offline | Never costs anything | Optional (`$0` alternative to Plaid) |
| **Plaid (Live Bank/Brokerage Sync)** | `mock` (`$0`), `sandbox` (`$0`), and **Limited Production** (`$0`, ~200 live API calls for personal testing, 1–3 business day free approval) | **Full Production is PAID** (monthly minimums / per-Item fees). Do **NOT** upgrade to a paid Plaid Production plan unless the user explicitly chooses to pay Plaid. | Optional |
| **Google Gemini API (AI Companion)** | `$0` Free Tier in Google AI Studio (PII is scrubbed before sending) | Paid tier only if user attaches Google Cloud billing for Zero-Data-Retention (~`$0.10–$0.50/mo`; set a budget cap). | Optional |
| **ngrok / Cloudflare HTTPS Tunnel** | `$0` (ngrok gives 1 permanent free static domain; Cloudflare Tunnels are free) | Paid only if upgrading beyond ngrok free limits | Only for Plaid OAuth banks (Chase, Citi, Fidelity, TD, Wealthfront) |
| **Google OAuth Sign-In** | `$0` (hidden by default) | Never costs anything | Optional (`ENABLE_GOOGLE_AUTH=true`) |

---

## 3. Agent Setup Decision Tree

Ask the user which setup track they want before creating keys:

1. **Track A — Instant `$0` Local (CSV Import / Mock Sandbox):** Zero external accounts. Run Docker Compose, register a local account, and upload bank CSV statements at `/imports`.
2. **Track B — Real Bank & Brokerage Sync (`$0` Plaid Limited Production):** Requires a free Plaid developer account (+ free ngrok static domain for OAuth banks like Chase, Citi, Fidelity, TD, Wealthfront).
3. **Optional Add-on — Coffer AI Companion (`$0` Google Gemini Free Tier):** Requires a free API key from [Google AI Studio](https://aistudio.google.com/apikey).

---

## 4. Step-by-Step Automated Setup Procedure

### Step 1: Verify Prerequisites
Run these checks:
```bash
docker --version
docker compose version
```
Ensure ports `3000` (web), `8000` (api), `5432` (postgres), and `6379` (redis) are free.

### Step 2: Generate `.env` with Strong Random Local Secrets
Never leave the default `SESSION_SECRET` or `TOKEN_ENCRYPTION_KEY` in production!
```bash
cp -n .env.example .env
```
Generate two fresh 64-character hex secrets and write them into `.env` (without committing `.env` — verify `.env` is in `.gitignore`):
```bash
openssl rand -hex 32   # -> SESSION_SECRET
openssl rand -hex 32   # -> TOKEN_ENCRYPTION_KEY
```
> **Important:** Once bank tokens or API keys are encrypted in Postgres, **back up `TOKEN_ENCRYPTION_KEY`** — changing it invalidates previously encrypted secrets.

### Step 3: Start the Core Stack
```bash
docker compose up -d --build
```
Verify all 5 core containers are running and healthy:
```bash
docker compose ps
curl -s http://localhost:8000/health
# Expected: {"status":"ok","env":"development","plaid_mode":"mock"}
```
Alembic migrations run automatically on `api` startup (`alembic upgrade head`).

### Step 4: Create Local Household Account & Configure Keys in UI
Direct the user to:
1. **`http://localhost:3000/register`** — create their local email/password household account.
2. **`http://localhost:3000/setup`** — interactive Setup & API Keys page where they can:
   - Stay in **Mock Mode** or jump straight to **`/imports`** for `$0` CSV imports.
   - Or enter & encrypt their **Plaid** credentials (Client ID, Secret, Mode, Redirect URI, Webhook URL, Country Codes) and click **Test Plaid Connection**.
   - Or enter & encrypt their **Google Gemini API Key** and click **Test Gemini Key**.

### Step 5 (Track B Only): Guide User Through Permanent HTTPS Domain + Plaid Limited Production
> **Critical Pitfall (Do the Permanent HTTPS URL FIRST!):** Almost all major US/CA banks (Chase, Citi, Fidelity, TD, Wealthfront, BofA, Capital One) use Plaid OAuth, which **rejects `http://localhost:3000`** and strictly requires a registered `https://` Redirect URI. Temporary random tunnels (e.g., Cloudflare Quick Tunnels) change URL on every Docker restart and break Plaid OAuth. Always set up a **permanent free static domain** first!

If the user wants live real-bank syncing:
1. **Free Permanent Static HTTPS Domain FIRST (60 seconds, `$0`):**
   - Have the user sign up at `https://dashboard.ngrok.com/signup`, go to **Domains → Create Domain** to claim their **1 free permanent static domain** (e.g., `your-name.ngrok-free.dev`), and copy their `NGROK_AUTHTOKEN`.
   - *(Alternative: if the user owns a domain, configure a free Cloudflare Named Tunnel pointing to `http://localhost:3000`.)*
   - Add `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` to `.env`, then start the tunnel profile:
     ```bash
     docker compose --profile tunnel up -d
     ```
2. **Plaid Account (`$0` Limited Production):**
   - Sign up at `https://dashboard.plaid.com/signup`.
   - In Plaid Dashboard → **Team Settings → API → Allowed redirect URIs**, register the permanent URL from Step 1:
     `https://<NGROK_DOMAIN>/oauth-callback`
   - Start with `Sandbox` (`Developers → Keys`) to verify connectivity, OR request free **Limited Production** access in the Plaid Dashboard (no credit card; usually approved in 1–3 business days).
   - In `http://localhost:3000/setup` (or `.env`), enter:
     - **Plaid Mode:** `production`
     - **Client ID & Production Secret**
     - **Redirect URI:** `https://<NGROK_DOMAIN>/oauth-callback`
     - **Webhook URL:** `https://<NGROK_DOMAIN>/api/v1/webhooks/plaid`
     - **Country Codes:** `US, CA` (or any ISO-2 country codes supported by Plaid)
   - Click **Save Plaid Settings** → **Test Plaid Connection** → **open Coffer via `https://<NGROK_DOMAIN>`** when linking OAuth banks so the bank's OAuth popup redirects back on the same HTTPS origin!

### Step 6 (Optional): Enable Google Sign-In
Only if the user explicitly asks for "Continue with Google":
1. Create an OAuth 2.0 Client ID (Web application) in Google Cloud Console.
2. Add Authorized Redirect URI: `http://localhost:3000/api/v1/auth/google/callback` (and `https://<NGROK_DOMAIN>/api/v1/auth/google/callback` if using a tunnel).
3. Set in `.env`:
   ```env
   ENABLE_GOOGLE_AUTH=true
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   ```
4. Restart `api`: `docker compose up -d api`.

---

## 5. Verification & Troubleshooting Cheatsheet

### Check Service Health & Logs
```bash
docker compose ps
docker logs --tail 80 personal_ledger_api
docker logs --tail 80 personal_ledger_worker
docker logs --tail 80 personal_ledger_web
```

### Run Backend Test Suite
```bash
cd apps/api && .venv/bin/pytest -q tests
# (or inside container: docker exec personal_ledger_api pytest -q)
```

### Common Issues & Fixes
- **Plaid OAuth redirect error (`INVALID_REDIRECT_URI`):** Make sure the exact `https://<NGROK_DOMAIN>/oauth-callback` URL is registered in Plaid Dashboard → Team Settings → API → Allowed redirect URIs **and** saved in `/setup` (or `.env`).
- **Only 30–90 days of transactions appear right after linking a bank:** Plaid sends `INITIAL_UPDATE` (~30 days) first, then delivers up to 730 days via `HISTORICAL_UPDATE` 1–3 minutes later. Click **Sync** in `/accounts` after ~2 minutes if webhooks were not configured.
- **Disconnect & revoke a Plaid Item (stops Plaid usage immediately):** Use the **Disconnect** button in `/accounts`, which calls Plaid's `/item/remove` and hides the old accounts so re-linking won't double-count.
- **Database migrations:** Run automatically on `api` startup via `alembic upgrade head`. Manually run with:
  ```bash
  docker exec personal_ledger_api alembic upgrade head
  ```

---

## 6. Repository Map (For Extending / Customizing)

- `apps/api/app/core/config.py` — Environment configuration & feature flags (`ENABLE_GOOGLE_AUTH`, etc.).
- `apps/api/app/models/integration_config.py` — Encrypted per-household BYOK Plaid & Gemini credentials table.
- `apps/api/app/services/integration_config_service.py` — Envelope encryption/decryption & per-household credential resolver.
- `apps/api/app/services/sync_service.py` — Atomic Plaid `/transactions/sync` + historical balance snapshot reconstruction.
- `apps/api/app/domain/categorizer.py` — Deterministic merchant/PFCv2 categorization rules & investment account-mask detection.
- `apps/api/app/domain/transfer_pairing.py` — Same-currency credit card & internal transfer pairing (preserves cross-currency wires & brokerage contributions).
- `apps/api/app/domain/cash_flow.py` — Multi-currency Cash Flow, Sankey DAG, Sankey drill-down, and Net Worth computation.
- `apps/api/app/domain/investments.py` — Holdings, Retirement (`401k`/`IRA`), CDs & Term Deposits, and ETF sub-classification (`SGOV`, `VTEB`, `GLD`, `IBIT`, `QQQ`/`VOO`).
- `apps/web/src/app/setup/page.tsx` — Public & authenticated Setup, Cost Guide & Encrypted API Keys UI.
- `apps/web/src/app/imports/page.tsx` — `$0` CSV Statement Importer (Chase, Amex, Capital One, BofA, TD EasyWeb, Apple Card, Generic).
