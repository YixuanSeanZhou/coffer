# 05 - REST & SSE API Contract (Phases 1–3)

All endpoints are served by FastAPI under `/api/v1` and proxied by Next.js on the same origin (`/api/v1/* -> http://api:8000/api/v1/*`) so `HttpOnly` cookies work seamlessly for both REST and `EventSource` SSE.

## Conventions
- **Auth:** `HttpOnly`, `SameSite=Lax` cookie named `ledger_session` (signed JWT). All authenticated routes scope data strictly to `session.household_id`.
- **Money:** Serialized as decimal strings (e.g., `"-42.50"`, `"5200.00"`) or numbers with 2–4 decimal precision; sign convention: **`+` = Inflow/Income**, **`-` = Outflow/Expense**.
- **Dates:** ISO-8601 (`YYYY-MM-DD` for dates, UTC ISO-8601 for timestamps).

---

## 1. Auth (`/api/v1/auth`)
- `POST /api/v1/auth/register`
  - Req: `{ "email": str, "password": str, "display_name": str, "household_name"?: str }`
  - Res `201`: `{ "user": UserOut, "household": HouseholdOut }` + sets `ledger_session` cookie.
- `POST /api/v1/auth/login`
  - Req: `{ "email": str, "password": str }`
  - Res `200`: `{ "user": UserOut, "household": HouseholdOut }` + sets `ledger_session` cookie.
- `POST /api/v1/auth/logout`
  - Res `204`: clears `ledger_session` cookie.
- `GET /api/v1/auth/me`
  - Res `200`: `{ "user": UserOut, "household": HouseholdOut }` (or `401`).

## 2. Institutions & Sync (`/api/v1/institutions`)
- `GET /api/v1/institutions`
  - Res `200`: `{ "items": InstitutionConnectionOut[] }`
  - `InstitutionConnectionOut`: `{ id, institution_id, institution_name, status, products_enabled, initial_update_complete, historical_update_complete, error_code, error_message, last_successful_sync, account_count }`
- `POST /api/v1/institutions/link-token`
  - Req: `{ "flow_type": "banking" | "investments", "connection_id"?: str }` (`connection_id` triggers Plaid Update Mode for `REQUIRES_REAUTH`)
  - Res `200`: `{ "link_token": str, "expiration": str, "mode": "sandbox" | "production" | "mock" }`
- `POST /api/v1/institutions/exchange-token`
  - Req: `{ "public_token": str, "institution_id"?: str, "institution_name"?: str, "flow_type"?: "banking" | "investments" }`
  - Res `201`: `{ "connection": InstitutionConnectionOut, "sync_job_id": str }`
- `POST /api/v1/institutions/{connection_id}/sync`
  - Triggers manual delta/backfill sync.
  - Res `202`: `{ "sync_job_id": str, "status": "QUEUED" }`
- `GET /api/v1/institutions/{connection_id}/sync-progress` *(SSE: `text/event-stream`)*
  - Emits JSON `data:` events:
    `{ "connection_id": str, "stage": "CONNECTING"|"INITIAL_SYNC"|"HISTORICAL_BACKFILL"|"ENRICHING"|"COMPLETE"|"ERROR", "transactions_imported": int, "oldest_date_fetched": str|null, "updated_at": str, "error_message"?: str }`
- `DELETE /api/v1/institutions/{connection_id}`
  - Calls Plaid `/item/remove`, marks `DISCONNECTED`, wipes encrypted token.
  - Res `200`: `{ "status": "DISCONNECTED", "connection_id": str }`

## 3. Webhooks (`/api/v1/webhooks`)
- `POST /api/v1/webhooks/plaid`
  - Verifies `Plaid-Verification` ES256 JWT + raw body SHA-256.
  - Res `200`: `{ "received": true }`

## 4. Accounts (`/api/v1/accounts`)
- `GET /api/v1/accounts`
  - Res `200`: `{ "accounts": AccountOut[], "summary": { "total_assets": str, "total_liabilities": str, "net_worth": str } }`
  - `AccountOut`: `{ id, connection_id, institution_name, name, official_name, mask, type, subtype, currency, current_balance, available_balance, credit_limit, is_hidden, updated_at }`
- `PATCH /api/v1/accounts/{account_id}`
  - Req: `{ "is_hidden"?: bool, "name"?: str }`
  - Res `200`: `AccountOut`

## 5. Categories (`/api/v1/categories`)
- `GET /api/v1/categories`
  - Res `200`: `{ "categories": CategoryOut[] }`
  - `CategoryOut`: `{ id, household_id, parent_id, name, group_type, icon, color }`
- `POST /api/v1/categories`
  - Req: `{ "name": str, "group_type": "INCOME"|"FIXED"|"VARIABLE"|"TRANSFER"|"SAVINGS", "parent_id"?: str, "icon"?: str, "color"?: str }`
  - Res `201`: `CategoryOut`

## 6. Transactions (`/api/v1/transactions`)
- `GET /api/v1/transactions`
  - Query params: `start_date`, `end_date`, `account_id`, `category_id`, `cash_flow_type`, `search`, `include_pending` (default `true`), `include_excluded` (default `false`), `page` (default `1`), `page_size` (default `50`, max `200`)
  - Res `200`: `{ "items": TransactionOut[], "total": int, "page": int, "page_size": int }`
  - `TransactionOut`: `{ id, account_id, account_name, institution_name, authorized_date, posted_date, merchant_name, raw_description, amount, currency, is_pending, effective_category_id, effective_category_name, effective_category_group, effective_category_color, auto_category_id, user_category_id, category_source, cash_flow_type, transfer_pair_id, is_excluded, notes, plaid_pfc_primary }`
- `PATCH /api/v1/transactions/{transaction_id}`
  - Req: `{ "user_category_id"?: str|null, "cash_flow_type"?: str, "is_excluded"?: bool, "notes"?: str|null }`
  - Sets `category_source = "USER"` when `user_category_id` is updated.
  - Res `200`: `TransactionOut`

## 7. Analytics & Cash Flow (`/api/v1/analytics`)
- `GET /api/v1/analytics/cash-flow`
  - Query params: `start_date`, `end_date` (defaults to current month or trailing 30d), `granularity` (`"month" | "week"`)
  - Res `200`:
    ```json
    {
      "start_date": "2026-10-01",
      "end_date": "2026-10-31",
      "total_inflows": "8500.00",
      "total_outflows": "5120.40",
      "fixed_expenses": "3100.00",
      "variable_expenses": "2020.40",
      "net_cash_flow": "3379.60",
      "savings_rate": 39.76,
      "monthly_burn_rate": "5120.40",
      "liquid_cash": "24500.00",
      "runway_months": 4.78,
      "by_category": [{ "category_id": "...", "name": "Housing", "group_type": "FIXED", "color": "#...", "amount": "2400.00", "percent": 46.87, "tx_count": 2 }],
      "trend": [{ "period": "2026-08", "inflows": "8400.00", "outflows": "5300.00", "net": "3100.00", "savings_rate": 36.9 }],
      "sankey": {
        "nodes": [{ "id": "inc_salary", "name": "Salary", "group": "INCOME", "color": "#10b981" }],
        "links": [{ "source": 0, "target": 2, "value": 8000.0 }]
      }
    }
    ```
- `GET /api/v1/analytics/net-worth`
  - Query params: `start_date`, `end_date`
  - Res `200`:
    ```json
    {
      "current_net_worth": "84200.00",
      "total_assets": "91500.00",
      "total_liabilities": "7300.00",
      "change_amount": "4150.00",
      "change_percent": 5.18,
      "history": [{ "date": "2026-10-01", "assets": "88000.00", "liabilities": "7950.00", "net_worth": "80050.00" }]
    }
    ```
- `POST /api/v1/analytics/run-enrichment`
  - Triggers transfer pairing & Tier-1/Tier-2 categorization on uncategorized household transactions.
  - Res `200`: `{ "transfers_paired": int, "transactions_categorized": int }`
