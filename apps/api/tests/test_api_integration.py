"""End-to-end FastAPI integration tests and multi-household IDOR security verification."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest


@pytest.mark.asyncio
async def test_full_end_to_end_api_lifecycle(
    api_client: httpx.AsyncClient,
) -> None:
    """Exercise register -> me -> link-token -> exchange-token -> sync -> accounts ->
    transactions -> manual override -> run-enrichment -> cash-flow -> net-worth.
    """
    # 1. Register user + household (sets HttpOnly ledger_session cookie)
    reg_resp = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "e2e-owner@example.com",
            "password": "StrongPassword123!",
            "display_name": "Alex Rivera",
            "household_name": "Rivera Family",
        },
    )
    assert reg_resp.status_code == 201, reg_resp.text
    reg_data = reg_resp.json()
    assert reg_data["user"]["email"] == "e2e-owner@example.com"
    assert reg_data["household"]["name"] == "Rivera Family"
    assert "ledger_session" in reg_resp.cookies

    # 2. Verify authenticated session via /auth/me
    me_resp = await api_client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200, me_resp.text
    me_data = me_resp.json()
    assert me_data["user"]["id"] == reg_data["user"]["id"]
    assert me_data["household"]["id"] == reg_data["household"]["id"]

    # 3. Create Plaid Link token in mock mode
    link_resp = await api_client.post(
        "/api/v1/institutions/link-token",
        json={"flow_type": "banking"},
    )
    assert link_resp.status_code == 200, link_resp.text
    link_data = link_resp.json()
    assert link_data["mode"] == "mock"
    assert link_data["link_token"].startswith("link-mock-banking-")

    # 4. Exchange public_token -> encrypts token, creates accounts, runs inline initial backfill
    exchange_resp = await api_client.post(
        "/api/v1/institutions/exchange-token",
        json={
            "public_token": "public-mock-chase-e2e-001",
            "institution_id": "ins_56",
            "institution_name": "Chase",
            "flow_type": "banking",
        },
    )
    assert exchange_resp.status_code == 201, exchange_resp.text
    exchange_data = exchange_resp.json()
    connection_id = exchange_data["connection"]["id"]
    assert exchange_data["connection"]["institution_name"] == "Chase"
    assert exchange_data["connection"]["account_count"] == 3
    assert exchange_data["sync_job_id"]

    # 5. Trigger manual sync (202 Accepted, runs inline delta sync cleanly)
    sync_resp = await api_client.post(f"/api/v1/institutions/{connection_id}/sync")
    assert sync_resp.status_code == 202, sync_resp.text
    assert sync_resp.json()["status"] == "QUEUED"

    # 6. Verify accounts & exact net worth summary (Checking 14850.42 + Savings 32400.00 - CC 2145.80)
    acc_resp = await api_client.get("/api/v1/accounts")
    assert acc_resp.status_code == 200, acc_resp.text
    acc_data = acc_resp.json()
    assert len(acc_data["accounts"]) == 3
    assert acc_data["summary"]["total_assets"] == "47250.42"
    assert acc_data["summary"]["total_liabilities"] == "2145.80"
    assert acc_data["summary"]["net_worth"] == "45104.62"

    # 7. Verify normalized transactions were imported (+inflow, -outflow, transfers paired)
    tx_resp = await api_client.get("/api/v1/transactions", params={"page_size": 200})
    assert tx_resp.status_code == 200, tx_resp.text
    tx_data = tx_resp.json()
    assert tx_data["total"] > 20
    tx_items = tx_data["items"]

    # Confirm positive inflows and negative outflows exist after sign inversion
    inflows = [t for t in tx_items if Decimal(t["amount"]) > 0 and t["cash_flow_type"] == "INCOME"]
    outflows = [t for t in tx_items if Decimal(t["amount"]) < 0 and t["cash_flow_type"] == "EXPENSE"]
    transfers = [t for t in tx_items if t["cash_flow_type"] == "TRANSFER"]
    assert len(inflows) > 0
    assert len(outflows) > 0
    assert len(transfers) >= 2

    # 8. Pick a non-transfer expense transaction & apply manual category override
    cat_resp = await api_client.get("/api/v1/categories")
    assert cat_resp.status_code == 200, cat_resp.text
    cats_by_name = {c["name"]: c for c in cat_resp.json()["categories"]}
    target_cat = cats_by_name["Travel & Flights"]

    target_tx = next(
        t for t in outflows if t["effective_category_id"] != target_cat["id"]
    )
    patch_resp = await api_client.patch(
        f"/api/v1/transactions/{target_tx['id']}",
        json={
            "user_category_id": target_cat["id"],
            "notes": "Reclassified for quarterly review",
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    patched = patch_resp.json()
    assert patched["user_category_id"] == target_cat["id"]
    assert patched["effective_category_id"] == target_cat["id"]
    assert patched["effective_category_name"] == "Travel & Flights"
    assert patched["category_source"] == "USER"
    assert patched["notes"] == "Reclassified for quarterly review"

    # 9. Run enrichment endpoint and verify manual user override is strictly preserved
    enrich_resp = await api_client.post("/api/v1/analytics/run-enrichment")
    assert enrich_resp.status_code == 200, enrich_resp.text
    enrich_data = enrich_resp.json()
    assert enrich_data["transfers_paired"] >= 0
    assert enrich_data["transactions_categorized"] >= 0

    verify_tx_resp = await api_client.get(
        "/api/v1/transactions",
        params={"search": "Reclassified for quarterly review"},
    )
    assert verify_tx_resp.status_code == 200
    found = [t for t in verify_tx_resp.json()["items"] if t["id"] == target_tx["id"]]
    assert len(found) == 1
    assert found[0]["user_category_id"] == target_cat["id"]
    assert found[0]["category_source"] == "USER"

    # 10. Query Cash Flow analytics across last 90 days
    today = date.today()
    start_90 = (today - timedelta(days=90)).isoformat()
    cf_resp = await api_client.get(
        "/api/v1/analytics/cash-flow",
        params={"start_date": start_90, "end_date": today.isoformat(), "granularity": "month"},
    )
    assert cf_resp.status_code == 200, cf_resp.text
    cf_data = cf_resp.json()
    total_in = Decimal(cf_data["total_inflows"])
    total_out = Decimal(cf_data["total_outflows"])
    fixed_exp = Decimal(cf_data["fixed_expenses"])
    var_exp = Decimal(cf_data["variable_expenses"])
    net_cf = Decimal(cf_data["net_cash_flow"])

    assert total_in > 0
    assert total_out > 0
    assert fixed_exp + var_exp == total_out
    assert total_in - total_out == net_cf
    assert len(cf_data["by_category"]) > 0
    assert len(cf_data["trend"]) > 0
    assert len(cf_data["sankey"]["nodes"]) > 0
    assert len(cf_data["sankey"]["links"]) > 0

    # 11. Query Net Worth analytics across last 180 days
    nw_resp = await api_client.get(
        "/api/v1/analytics/net-worth",
        params={
            "start_date": (today - timedelta(days=180)).isoformat(),
            "end_date": today.isoformat(),
        },
    )
    assert nw_resp.status_code == 200, nw_resp.text
    nw_data = nw_resp.json()
    assert nw_data["total_assets"] == "47250.42"
    assert nw_data["total_liabilities"] == "2145.80"
    assert nw_data["current_net_worth"] == "45104.62"
    assert len(nw_data["history"]) >= 2

    # 12. Verify Household A can read its own SSE sync-progress stream (completes cleanly)
    sse_resp = await api_client.get(f"/api/v1/institutions/{connection_id}/sync-progress")
    assert sse_resp.status_code == 200
    assert "text/event-stream" in sse_resp.headers["content-type"]
    assert '"stage": "COMPLETE"' in sse_resp.text or '"stage":"COMPLETE"' in sse_resp.text


@pytest.mark.asyncio
async def test_multi_household_idor_protection(
    api_client_factory: Callable[[], httpx.AsyncClient],
) -> None:
    """Verify Household B receives 404 on every cross-tenant mutation/stream of Household A."""
    client_a = api_client_factory()
    client_b = api_client_factory()

    # Register Household A and link a Chase connection (provisions accounts & transactions)
    reg_a = await client_a.post(
        "/api/v1/auth/register",
        json={
            "email": "tenant-a@example.com",
            "password": "PasswordA123!",
            "display_name": "Tenant A",
            "household_name": "Household A",
        },
    )
    assert reg_a.status_code == 201

    exch_a = await client_a.post(
        "/api/v1/institutions/exchange-token",
        json={"public_token": "public-mock-chase-tenant-a"},
    )
    assert exch_a.status_code == 201
    conn_a_id = exch_a.json()["connection"]["id"]

    acc_a_resp = await client_a.get("/api/v1/accounts")
    assert acc_a_resp.status_code == 200
    acc_a = acc_a_resp.json()["accounts"][0]
    acc_a_id = acc_a["id"]
    acc_a_original_name = acc_a["name"]

    tx_a_resp = await client_a.get("/api/v1/transactions", params={"page_size": 10})
    assert tx_a_resp.status_code == 200
    tx_a = tx_a_resp.json()["items"][0]
    tx_a_id = tx_a["id"]

    # Register Household B in an independent cookie jar
    reg_b = await client_b.post(
        "/api/v1/auth/register",
        json={
            "email": "tenant-b@example.com",
            "password": "PasswordB123!",
            "display_name": "Tenant B",
            "household_name": "Household B",
        },
    )
    assert reg_b.status_code == 201

    # Household B sees ZERO of Household A's data on list endpoints
    assert (await client_b.get("/api/v1/accounts")).json()["accounts"] == []
    assert (await client_b.get("/api/v1/transactions")).json()["items"] == []
    assert (await client_b.get("/api/v1/institutions")).json()["items"] == []

    # IDOR 1: Household B attempts PATCH on Household A's account -> 404
    idor_patch_acc = await client_b.patch(
        f"/api/v1/accounts/{acc_a_id}",
        json={"name": "Hijacked Account", "is_hidden": True},
    )
    assert idor_patch_acc.status_code == 404

    # IDOR 2: Household B attempts PATCH on Household A's transaction -> 404
    idor_patch_tx = await client_b.patch(
        f"/api/v1/transactions/{tx_a_id}",
        json={"notes": "IDOR tampered note", "is_excluded": True},
    )
    assert idor_patch_tx.status_code == 404

    # IDOR 3: Household B attempts DELETE on Household A's institution -> 404
    idor_delete_inst = await client_b.delete(f"/api/v1/institutions/{conn_a_id}")
    assert idor_delete_inst.status_code == 404

    # IDOR 4: Household B attempts GET on Household A's SSE sync-progress stream -> 404
    idor_sse = await client_b.get(f"/api/v1/institutions/{conn_a_id}/sync-progress")
    assert idor_sse.status_code == 404

    # IDOR 5: Household B attempts POST manual sync on Household A's institution -> 404
    idor_sync = await client_b.post(f"/api/v1/institutions/{conn_a_id}/sync")
    assert idor_sync.status_code == 404

    # IDOR 6: Household B attempts Update Mode link-token on Household A's institution -> 404
    idor_update_link = await client_b.post(
        "/api/v1/institutions/link-token",
        json={"flow_type": "banking", "connection_id": conn_a_id},
    )
    assert idor_update_link.status_code == 404

    # Verify Household A's resources are completely untouched
    verify_acc = await client_a.get("/api/v1/accounts")
    matched_acc = next(a for a in verify_acc.json()["accounts"] if a["id"] == acc_a_id)
    assert matched_acc["name"] == acc_a_original_name
    assert matched_acc["is_hidden"] is False

    verify_inst = await client_a.get("/api/v1/institutions")
    assert any(
        c["id"] == conn_a_id and c["status"] == "ACTIVE"
        for c in verify_inst.json()["items"]
    )
