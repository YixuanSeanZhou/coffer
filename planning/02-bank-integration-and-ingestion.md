# 02 - Deep Dive: Plaid Integration & Ingestion Pipeline

## 1. Overview & Design Principles

The bank and brokerage ingestion pipeline is built exclusively on **Plaid** (Transactions + Investments). It is engineered to:
1. Provide a zero-friction, trusted OAuth/login modal via **Plaid Link** (`react-plaid-link`).
2. Protect Plaid `access_token`s with a pluggable `TokenCipher` (local AES-256-GCM in dev, AWS KMS envelope encryption in prod).
3. Handle asynchronous historical backfills (up to 24 months) without blocking HTTP requests, streaming deterministic progress to the browser over **Redis Pub/Sub $\rightarrow$ FastAPI SSE**.
4. Maintain 100% transaction consistency via atomic end-of-loop cursor commits for `/transactions/sync`, and dedicated snapshot/date-range pipelines for Plaid Investments.
5. Verify every Plaid webhook cryptographically via **ES256 JWT / JWKS** and safely coalesce concurrent webhook bursts without data loss.

---

## 2. Account Connection Flow (The Plaid Link Handshake)

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Frontend as Next.js Web App / Modal
    participant API as FastAPI Server
    participant Cipher as TokenCipher (AES-GCM / KMS)
    participant Plaid as Plaid API
    participant Redis as Redis (ARQ Queue + Pub/Sub)
    participant Worker as ARQ Worker Process

    User->>Frontend: Clicks "Connect Bank" or "Connect Brokerage"
    Frontend->>API: POST /api/institutions/link-token { flow_type: "banking" | "investments" }
    API->>Plaid: POST /link/token/create (products, optional_products, webhook_url)
    Plaid-->>API: Return link_token
    API-->>Frontend: Return link_token

    Frontend->>Frontend: Open Plaid Link Modal (usePlaidLink({ token }))
    User->>Frontend: Selects institution & completes OAuth / 2FA
    Plaid-->>Frontend: onSuccess(public_token, metadata)

    Frontend->>API: POST /api/institutions/exchange-token { public_token, metadata }
    API->>Plaid: POST /item/public_token/exchange { public_token }
    Plaid-->>API: Return { access_token, item_id }

    API->>API: Pre-generate connection_id = uuid4()
    API->>Cipher: encrypt(access_token, aad=str(connection_id))
    Cipher-->>API: { ciphertext, encrypted_dek, iv, auth_tag, key_version }

    API->>API: Save InstitutionConnection (status="PENDING_INITIAL_SYNC") & Accounts
    API->>Redis: SET sync_state:{connection_id} (stage="CONNECTING")
    API->>Redis: Enqueue ARQ Job: "INITIAL_BACKFILL" { connection_id }
    API-->>Frontend: HTTP 201 { connection_id, status: "PENDING_INITIAL_SYNC" }
    Frontend->>API: Open EventSource GET /api/institutions/{connection_id}/sync-progress
```

### 2.1 Product Configuration Gotcha (`products` vs. `optional_products`)
* **Never pass `products=["transactions", "investments"]` as joint required products.** If an institution only supports banking (e.g., a local credit union) or only investments (e.g., Vanguard), Plaid Link will reject or hide the institution.
* **Solution:** Offer two clear user choices (or separate buttons):
  * **Connect Bank / Credit Card:** `products=["transactions"]`, `optional_products=["investments"]` (picks up linked brokerage accounts at Chase/Schwab if present without breaking pure banks).
  * **Connect Brokerage / Retirement:** `products=["investments"]`, `optional_products=["transactions"]`.

### 2.2 Secrets & Envelope Encryption (`TokenCipher`)
* **Zero Credential Exposure:** Bank usernames, passwords, and MFA codes stay strictly inside Plaid's iframe/OAuth popup.
* **Pluggable `TokenCipher` Interface:**
  * **Local Development (`LocalAesGcmCipher`):** Uses a 32-byte key from `.env` (`TOKEN_ENCRYPTION_KEY`) with random 96-bit `iv`, `AES-256-GCM`, and `AAD = str(connection_id)` (`encrypted_dek = NULL`, `key_version = 1`).
  * **Production (`AwsKmsEnvelopeCipher`):** Calls KMS `GenerateDataKey(AES_256)` to produce a per-record plaintext DEK and `encrypted_dek`; encrypts `access_token` with the DEK (`AES-256-GCM`, `AAD = str(connection_id)`), discards plaintext DEK from memory, and stores `encrypted_access_token`, `encrypted_dek`, `iv`, `auth_tag`, and `key_version`.
* **Binding AAD:** `connection_id` is pre-generated in Python (`uuid.uuid4()`) before encryption so the ciphertext is cryptographically bound to that exact row.

### 2.3 Disconnecting an Institution (Preventing Billing Leaks)
When a user disconnects an account:
1. FastAPI decrypts `access_token` and calls Plaid's **`POST /item/remove`** so Plaid revokes the token and **stops recurring monthly per-Item billing**.
2. Sets `institution_connections.status = "DISCONNECTED"`, wipes `encrypted_access_token` / `encrypted_dek`, and optionally archives or deletes accounts per user preference.

---

## 3. Historical Backfill & Real-Time SSE Progress

When a bank is linked, Plaid compiles historical data asynchronously (typically 5–15 seconds for the first ~30 days, and 30 seconds to 3 minutes for up to 24 months).

```mermaid
stateDiagram-v2
    [*] --> CONNECTING: Token Exchanged
    CONNECTING --> INITIAL_SYNC: First /transactions/sync activates webhooks
    INITIAL_SYNC --> HISTORICAL_BACKFILL: Webhook SYNC_UPDATES_AVAILABLE (initial_update_complete=true)
    HISTORICAL_BACKFILL --> ENRICHING: Webhook SYNC_UPDATES_AVAILABLE (historical_update_complete=true)
    ENRICHING --> COMPLETE: Categorization + Transfer Pairing Complete
    COMPLETE --> [*]
```

### 3.1 Realistic Backfill Lifecycle
1. **Webhook Activation Call (`cursor = ""`):**
   Immediately after token exchange, ARQ executes an initial `/transactions/sync` call with `cursor = ""`. Often this first call returns `added: []` while Plaid initializes the institution fetch; its primary role is ensuring Plaid activates `SYNC_UPDATES_AVAILABLE` webhooks for the Item.
2. **Initial Tranche (~30 Days):**
   Seconds later, Plaid fires `SYNC_UPDATES_AVAILABLE` with `initial_update_complete: true`. The ARQ worker pulls the first ~30 days so the user sees recent activity immediately.
3. **Full Historical Backfill (Up to 24 Months):**
   Once Plaid finishes extracting historical statements, it fires `SYNC_UPDATES_AVAILABLE` with `historical_update_complete: true`. The worker paginates through the full history and triggers enrichment and transfer pairing.

### 3.2 Cross-Process SSE Progress Bridge (ARQ $\rightarrow$ Redis $\rightarrow$ FastAPI)
Because **FastAPI (`uvicorn`) and ARQ (`arq worker`) run in separate OS processes**, the worker cannot push to FastAPI's in-memory connections directly. We use a **State Key + Pub/Sub** pattern:

1. **ARQ Worker Publishes Progress:**
   On every stage transition or completed sync, ARQ executes two Redis commands:
   * `SET sync_state:{connection_id} <json_payload> EX 3600` (durable latest snapshot for late joiners or browser reconnects)
   * `PUBLISH sync_progress:{connection_id} <json_payload>` (live push to connected subscribers)
2. **FastAPI SSE Endpoint (`GET /api/institutions/{connection_id}/sync-progress`):**
   * Authenticates the user via same-origin **HttpOnly cookie** (proxied through Next.js `/api/*`) and verifies `connection.household_id == session.household_id`.
   * Immediately reads `GET sync_state:{connection_id}` and yields it as the first SSE event.
   * Subscribes to `sync_progress:{connection_id}` via `redis.asyncio.pubsub()` and streams updates until `stage` is `COMPLETE` or `ERROR`.
   * Sends `: ping\n\n` keepalive comments every 20 seconds and sets headers `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

#### Standardized SSE Event Payload
Because Plaid `/transactions/sync` does not report total transaction count upfront, we stream deterministic stages and factual counts instead of guessed percentages:
```json
{
  "connection_id": "c129e928-8098-4796-a19c-850dca0ee231",
  "stage": "HISTORICAL_BACKFILL",
  "transactions_imported": 842,
  "oldest_date_fetched": "2024-12-03",
  "updated_at": "2026-11-21T16:14:22Z"
}
```
Valid `stage` values: `CONNECTING | INITIAL_SYNC | HISTORICAL_BACKFILL | ENRICHING | COMPLETE | ERROR`.

---

## 4. Webhook Security & Event-Driven Sync Engine

### 4.1 Plaid Webhook Verification (ES256 JWT / JWKS)
Plaid does **not** use HMAC-SHA256 shared secrets. Every webhook request to `POST /api/webhooks/plaid` **must** pass strict cryptographic verification before any job is enqueued:

1. Read the **raw, unparsed HTTP request body bytes** (`raw_body = await request.body()`) before JSON parsing.
2. Extract the `Plaid-Verification` header JWT; decode its header unverified and assert `alg == "ES256"` and extract `kid`.
3. Look up the public JWK for `kid` in Redis cache (24h TTL); on cache miss, fetch via `POST /webhook_verification_key/get` from Plaid.
4. Verify the JWT signature with the EC public key and assert `now - payload["iat"] <= 300` (5-minute replay protection).
5. Compute `hashlib.sha256(raw_body).hexdigest()` and verify with `hmac.compare_digest(computed_sha256, payload["request_body_sha256"])`.
6. Acknowledge immediately with `HTTP 200` and enqueue the corresponding ARQ job (`DELTA_SYNC` or `INVESTMENTS_SYNC`).

*Local Development Note:* Use **ngrok** or **Cloudflare Tunnel** to expose `/api/webhooks/plaid` during Phase 2 development, and trigger synthetic events via Plaid's `/sandbox/item/fire_webhook` endpoint.

### 4.2 Distributed Lock + `sync_dirty` Coalescing Pattern
A simple short-TTL lock that drops duplicate webhooks has two failure modes: lock expiry during long backfills and silently dropping a new webhook that arrives mid-sync. Instead:
1. Acquire `SET sync_lock:{connection_id} <owner_uuid> NX EX 300` (renewed every 60s while active).
2. **If lock is already held:** Do **not** drop the webhook—execute `SET sync_dirty:{connection_id} 1 EX 600` and return cleanly.
3. **When the active sync finishes:** Atomically check-and-delete `sync_dirty:{connection_id}` and release `sync_lock:{connection_id}` via a Lua script verifying `<owner_uuid>`. If `sync_dirty` was set, immediately enqueue one follow-up `DELTA_SYNC` job.

### 4.3 Atomic `/transactions/sync` Worker Algorithm (Banking & Credit Cards)

> **Critical Invariant:** `next_cursor` must **only** be committed to PostgreSQL **after `has_more == False`**. Committing intermediate cursors inside the pagination loop violates Plaid's contract and causes data corruption if a mutation occurs mid-pagination.

```python
MAX_PAGINATION_RETRIES = 5

async def run_transactions_sync(ctx, connection_id: str, job_type: str = "DELTA_SYNC"):
    db, redis, cipher, plaid = ctx["db"], ctx["redis"], ctx["cipher"], ctx["plaid"]

    connection = await db.get_connection(connection_id)
    access_token = cipher.decrypt(
        connection.encrypted_access_token,
        encrypted_dek=connection.encrypted_dek,
        iv=connection.iv,
        auth_tag=connection.auth_tag,
        aad=str(connection.id),
    )

    original_cursor = connection.sync_cursor or ""
    await publish_sync_state(redis, connection_id, stage="INITIAL_SYNC" if not original_cursor else "HISTORICAL_BACKFILL")

    for attempt in range(1, MAX_PAGINATION_RETRIES + 1):
        cursor = original_cursor
        has_more = True
        added, modified, removed, latest_accounts = [], [], [], []

        try:
            while has_more:
                resp = await plaid.transactions_sync(
                    access_token=access_token,
                    cursor=cursor,
                    count=500,
                )
                added.extend(resp["added"])
                modified.extend(resp["modified"])
                removed.extend([tx["transaction_id"] for tx in resp["removed"]])
                latest_accounts = resp.get("accounts", latest_accounts)
                has_more = resp["has_more"]
                cursor = resp["next_cursor"]
            break  # Full pagination loop succeeded
        except MutationDuringPaginationError:
            if attempt == MAX_PAGINATION_RETRIES:
                await db.mark_sync_job_failed(connection_id, "Max pagination retries exceeded")
                await publish_sync_state(redis, connection_id, stage="ERROR")
                raise
            # Discard partial pages and restart from original_cursor with exponential backoff
            await asyncio.sleep(2 ** attempt)

    # Normalize Plaid signs (+outflow -> -outflow, -inflow -> +inflow)
    normalized_upserts = [normalize_plaid_tx(tx) for tx in (added + modified)]

    # Single atomic DB commit for data + balances + daily snapshots + final next_cursor
    async with db.transaction():
        if latest_accounts:
            await db.upsert_accounts_and_daily_snapshots(connection.id, latest_accounts)
        if normalized_upserts:
            # Upsert updates Plaid/auto fields ONLY; NEVER overwrites user_category_id, notes, is_excluded
            await db.upsert_transactions_preserving_user_edits(connection.id, normalized_upserts)
        if removed:
            await db.soft_delete_transactions(removed)

        await db.update_connection_sync_state(
            connection_id=connection.id,
            sync_cursor=cursor,
            status="ACTIVE",
            last_successful_sync=utcnow(),
        )

    oldest_date = min((tx["posted_date"] for tx in normalized_upserts), default=None)
    await publish_sync_state(
        redis,
        connection_id,
        stage="ENRICHING" if added else "COMPLETE",
        transactions_imported=len(added),
        oldest_date_fetched=str(oldest_date) if oldest_date else None,
    )

    if added:
        await ctx["arq_pool"].enqueue_job("enrich_and_pair_transfers", connection_id)
```

---

## 5. Plaid Investments Ingestion Pipeline (Phase 4A)

Unlike banking transactions, **Plaid Investments does NOT offer a `/sync` cursor endpoint**. It uses two separate endpoints and webhook sets:

| Capability | Endpoint | Sync Mechanism | Webhooks |
| :--- | :--- | :--- | :--- |
| **Holdings & Balances** | `POST /investments/holdings/get` | Full point-in-time snapshot. Upsert `securities` by `external_security_id`, upsert active `holdings`, **zero/remove closed positions** absent from the snapshot, and record daily `holding_snapshots` + `account_balance_snapshots`. | `HOLDINGS: DEFAULT_UPDATE` |
| **Investment Activity** | `POST /investments/transactions/get` | Date-range (`start_date`, `end_date`) with `offset`/`count` pagination. Initial backfill pulls 24 months in 6-month chunks; incremental syncs use a **30-day rolling lookback window** to catch late-settling trades/dividends and upsert by `external_inv_tx_id`. | `INVESTMENTS_TRANSACTIONS: DEFAULT_UPDATE`, `INVESTMENTS_TRANSACTIONS: HISTORICAL_UPDATE` |

* **Daily Cron Job (ARQ):** Even if no trade occurred, an ARQ cron job runs after US market close (e.g., 21:00 UTC) to refresh `/investments/holdings/get` and write daily `account_balance_snapshots` and `holding_snapshots` for accurate Net Worth curves.

---

## 6. Banking Edge Cases & Mitigations

| Edge Case | Description | Mitigation Strategy |
| :--- | :--- | :--- |
| **Pending $\rightarrow$ Posted Mutation** | A $50.00 gas station hold starts as `is_pending = true` (`tx_tmp_123`), then settles 2 days later as $45.00 (`tx_post_456`) with `pending_transaction_id = tx_tmp_123`. | Upsert `tx_post_456`, carry over any `user_category_id`/`notes` from `tx_tmp_123`, and soft-delete (`deleted_at = NOW()`) the pending row matching `pending_transaction_id`. |
| **Mid-Pagination Mutation** | Bank activity changes while paging 3 of 5, raising `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`. | Discard accumulated in-memory pages, reset to `original_cursor`, sleep with exponential backoff (`2**attempt`), and restart up to 5 attempts before persisting failure in `sync_jobs`. |
| **Expired Login / MFA Re-auth** | Bank OAuth consent expires or user changes password (`ITEM_LOGIN_REQUIRED` / `PENDING_EXPIRATION`). | Set `status = "REQUIRES_REAUTH"`, store `error_code` / `consent_expiration_time`, show banner in UI, and launch Plaid Link in **Update Mode** (`link_token` created with existing `access_token`). |
| **Internal Transfers & CC Payments** | Money moves from Checking to Savings or pays a Credit Card; ACH legs typically post **1–5 business days apart**. | Post-sync transfer matcher searches distinct accounts in the same `household_id` for opposite-sign, equal-magnitude transactions within a **$\pm 5$ business day window**, linking them via `transfer_pair_id` and marking `cash_flow_type = 'TRANSFER'`. |
| **Sign Inversion Across Accounts** | Plaid uses `+` for outflows and `-` for inflows, while Credit/Loan balances are positive debts. | Invert Plaid transaction amounts at ingestion (`+inflow`, `-outflow`) and keep all Net Worth / Cash Flow math inside one unit-tested domain service. |
| **PII & LLM Categorization** | Raw descriptions contain names, payroll IDs, or medical providers. | Tier 1: Plaid `personal_finance_category` (PFCv2) + deterministic merchant rules (handles ~85–90% free & locally). Tier 2: Scrub PII (regex for account numbers, names) before calling zero-data-retention (ZDR) LLM batch endpoints only on remaining `UNCATEGORIZED` rows. |
| **Per-Institution Rate Limits** | ARQ has no built-in per-bank rate limiter or DLQ. | Enforce a lightweight Redis sliding-window token bucket per `institution_id`, and persist terminal job errors in PostgreSQL `sync_jobs` with admin/user retry triggers. |
