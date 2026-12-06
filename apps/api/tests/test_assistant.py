"""Unit and integration tests for the Muse-style AI Financial Companion (/api/v1/assistant)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx

from app.core.config import settings
from app.core.security import SESSION_COOKIE_NAME, create_session_token
from app.models.enums import AccountType, CashFlowType, ConnectionStatus
from app.services.companion_service import GEMINI_API_BASE_URL


def _authenticate_client(
    client: httpx.AsyncClient,
    user_id: uuid.UUID,
    household_id: uuid.UUID,
) -> None:
    token = create_session_token(user_id=user_id, household_id=household_id)
    client.cookies.set(SESSION_COOKIE_NAME, token)


@pytest.mark.asyncio
async def test_assistant_status_configured_vs_unconfigured(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, hh_a = household_a

    # Unauthenticated request must be rejected
    unauth = await api_client.get("/api/v1/assistant/status")
    assert unauth.status_code == 401

    _authenticate_client(api_client, user_a.id, hh_a.id)

    # 1. Unconfigured
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "llm_provider", "none")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    resp = await api_client.get("/api/v1/assistant/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is False
    assert body["provider"] == "gemini"
    assert body["model"] == "gemini-3.5-flash-lite"
    assert "scrub" in body["free_tier_privacy_notice"].lower()

    # 2. Configured via dedicated GEMINI_API_KEY
    monkeypatch.setattr(settings, "gemini_api_key", "AIza-test-dedicated-key")
    resp2 = await api_client.get("/api/v1/assistant/status")
    assert resp2.status_code == 200
    assert resp2.json()["configured"] is True

    # 3. Configured via fallback LLM_PROVIDER=gemini + LLM_API_KEY
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "llm_api_key", "AIza-test-fallback-key")
    resp3 = await api_client.get("/api/v1/assistant/status")
    assert resp3.status_code == 200
    assert resp3.json()["configured"] is True

    # 4. OpenAI LLM_API_KEY must NOT mark Gemini companion configured
    monkeypatch.setattr(settings, "llm_provider", "openai")
    resp4 = await api_client.get("/api/v1/assistant/status")
    assert resp4.status_code == 200
    assert resp4.json()["configured"] is False


@pytest.mark.asyncio
async def test_assistant_chat_local_fallback_without_api_key(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "llm_provider", "none")
    monkeypatch.setattr(settings, "llm_api_key", "")

    # Fresh household with 0 connections -> should recommend Plaid Link action
    resp = await api_client.post(
        "/api/v1/assistant/chat",
        json={
            "messages": [{"role": "user", "content": "Help me get started with Personal Ledger"}],
            "page_context": {"route": "/"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["model_used"] == "local-fallback"
    assert data["tools_used"] == ["get_onboarding_status"]
    assert "GEMINI_API_KEY" in data["reply"]
    assert "aistudio.google.com/apikey" in data["reply"]
    assert any(
        a["type"] == "OPEN_PLAID_LINK" and a["flow_type"] == "banking"
        for a in data["actions"]
    )
    assert 2 <= len(data["suggested_prompts"]) <= 3

    # Add a connection + account + uncategorized transaction -> should surface RUN_ENRICHMENT
    conn = await make_connection(hh_a.id, user_a.id, institution_name="Chase")
    acc = await make_account(hh_a.id, connection_id=conn.id, name="Chase Checking")
    await make_transaction(
        acc.id,
        posted_date=date.today() - timedelta(days=2),
        amount=Decimal("-42.5000"),
        raw_description="MYSTERY LOCAL SHOP",
        auto_category_id=None,
    )

    resp2 = await api_client.post(
        "/api/v1/assistant/chat",
        json={
            "messages": [{"role": "user", "content": "What is my setup status?"}],
            "page_context": {"route": "/"},
        },
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert "Chase" in data2["reply"]
    assert "1 uncategorized" in data2["reply"]
    assert any(a["type"] == "RUN_ENRICHMENT" for a in data2["actions"])


@pytest.mark.asyncio
async def test_assistant_gemini_multiturn_tool_calls_and_pii_scrubbing(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    system_categories: dict[str, Any],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    monkeypatch.setattr(settings, "gemini_api_key", "AIza-secret-test-key-999")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    conn = await make_connection(hh_a.id, user_a.id, institution_name="Chase")
    checking = await make_account(
        hh_a.id,
        connection_id=conn.id,
        name="Chase Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("15000.0000"),
    )

    today = date.today()
    start_d = today - timedelta(days=29)

    await make_transaction(
        checking.id,
        posted_date=today - timedelta(days=10),
        amount=Decimal("6000.0000"),
        merchant_name="Gusto Payroll",
        raw_description="GUSTO PAYROLL DIRECT DEP",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await make_transaction(
        checking.id,
        posted_date=today - timedelta(days=5),
        amount=Decimal("-2200.0000"),
        merchant_name="Avalon Bay",
        raw_description="AVALON BAY RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    # Transaction containing rich raw PII across merchant_name, raw_description, and notes
    await make_transaction(
        checking.id,
        posted_date=today - timedelta(days=2),
        amount=Decimal("-185.0000"),
        merchant_name="ZELLE TO JOHN DOE 415-555-0199",
        raw_description="ZELLE TO JOHN DOE alice.private@example.com SSN 123-45-6789 ACCT 9876543210",
        notes="Reimbursement for jane.smith@corp.io phone 212-555-8844",
        auto_category_id=system_categories["Dining & Coffee"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    captured_requests: list[tuple[httpx.Request, dict[str, Any]]] = []
    call_count = 0

    def _gemini_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append((request, payload))

        if call_count == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "get_cash_flow_summary",
                                            "args": {
                                                "start_date": start_d.isoformat(),
                                                "end_date": today.isoformat(),
                                            },
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "search_transactions",
                                            "args": {"search": "ZELLE", "limit": 10},
                                        }
                                    },
                                ],
                            }
                        }
                    ]
                },
            )

        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": (
                                        "Here is your cash flow summary:\n\n"
                                        "- **Total Inflows:** **$6,000.00**\n"
                                        "- **Total Outflows:** **$2,385.00**\n"
                                        "- **Net Cash Flow:** **$3,615.00** (**60.25%** savings rate)\n"
                                        "- Found 1 recent Zelle expense of **-$185.00**."
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    url = f"{GEMINI_API_BASE_URL}/gemini-3.5-flash-lite:generateContent"
    with respx.mock(assert_all_called=True) as mock_gemini:
        mock_gemini.post(url).mock(side_effect=_gemini_handler)

        resp = await api_client.post(
            "/api/v1/assistant/chat",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": "Summarize my cash flow and check my recent Zelle transactions.",
                    }
                ],
                "page_context": {
                    "route": "/",
                    "start_date": start_d.isoformat(),
                    "end_date": today.isoformat(),
                    "chart_focus": "sankey",
                },
            },
        )

    assert resp.status_code == 200
    assert call_count == 2
    body = resp.json()
    assert body["model_used"] == "gemini-3.5-flash-lite"
    assert body["tools_used"] == ["get_cash_flow_summary", "search_transactions"]
    assert "$6,000.00" in body["reply"]
    assert any(
        a["type"] == "NAVIGATE" and a["href"] == "/transactions"
        for a in body["actions"]
    )
    assert 2 <= len(body["suggested_prompts"]) <= 3

    # Verify API key is sent in x-goog-api-key header, NEVER in URL query string
    req1, _payload1 = captured_requests[0]
    assert req1.headers.get("x-goog-api-key") == "AIza-secret-test-key-999"
    assert "AIza-secret-test-key-999" not in str(req1.url)

    # Verify Round 2 functionResponse payloads
    _req2, payload2 = captured_requests[1]
    tool_turn = payload2["contents"][-1]
    assert tool_turn["role"] == "user"
    resp_by_name = {
        part["functionResponse"]["name"]: part["functionResponse"]["response"]
        for part in tool_turn["parts"]
    }

    # Check exact cash flow totals passed to Gemini
    cf_resp = resp_by_name["get_cash_flow_summary"]
    assert cf_resp["total_inflows"] == "6000.00"
    assert cf_resp["total_outflows"] == "2385.00"
    assert cf_resp["net_cash_flow"] == "3615.00"
    assert cf_resp["fixed_expenses"] == "2200.00"
    assert cf_resp["variable_expenses"] == "185.00"
    assert len(cf_resp["sankey_flows"]) > 0

    # Check strict PII scrubbing in search_transactions functionResponse sent to Gemini
    serialized_tx_payload = json.dumps(resp_by_name["search_transactions"])
    assert "123-45-6789" not in serialized_tx_payload
    assert "alice.private@example.com" not in serialized_tx_payload
    assert "jane.smith@corp.io" not in serialized_tx_payload
    assert "415-555-0199" not in serialized_tx_payload
    assert "212-555-8844" not in serialized_tx_payload
    assert "9876543210" not in serialized_tx_payload
    assert "JOHN DOE" not in serialized_tx_payload

    assert "[REDACTED_SSN]" in serialized_tx_payload
    assert "[REDACTED_EMAIL]" in serialized_tx_payload
    assert "[REDACTED_PHONE]" in serialized_tx_payload
    assert "[REDACTED_NUMBER]" in serialized_tx_payload
    assert "[REDACTED_NAME]" in serialized_tx_payload


@pytest.mark.asyncio
async def test_assistant_gemini_404_model_fallback_chain(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    monkeypatch.setattr(settings, "gemini_api_key", "AIza-fallback-test-key")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    primary_url = f"{GEMINI_API_BASE_URL}/gemini-3.5-flash-lite:generateContent"
    fallback_url = f"{GEMINI_API_BASE_URL}/gemini-2.5-flash-lite:generateContent"

    with respx.mock(assert_all_called=True) as mock_gemini:
        mock_gemini.post(primary_url).mock(
            return_value=httpx.Response(
                404,
                json={"error": {"code": 404, "message": "Model not found"}},
            )
        )
        mock_gemini.post(fallback_url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "text": (
                                            "Plaid Link uses OAuth so Personal Ledger never sees "
                                            "your bank password, and tokens are encrypted with AES-256-GCM."
                                        )
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        )

        resp = await api_client.post(
            "/api/v1/assistant/chat",
            json={
                "messages": [
                    {"role": "user", "content": "How are my bank tokens secured?"}
                ],
                "page_context": {"route": "/"},
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["model_used"] == "gemini-2.5-flash-lite"
    assert "AES-256-GCM" in body["reply"]


@pytest.mark.asyncio
async def test_assistant_gemini_429_graceful_rate_limit(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    monkeypatch.setattr(settings, "gemini_api_key", "AIza-rate-limit-key")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    url = f"{GEMINI_API_BASE_URL}/gemini-3.5-flash-lite:generateContent"
    with respx.mock(assert_all_called=True) as mock_gemini:
        mock_gemini.post(url).mock(
            return_value=httpx.Response(
                429,
                json={
                    "error": {
                        "code": 429,
                        "status": "RESOURCE_EXHAUSTED",
                        "message": "Quota exceeded",
                    }
                },
            )
        )

        resp = await api_client.post(
            "/api/v1/assistant/chat",
            json={
                "messages": [{"role": "user", "content": "Check my spending"}],
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert "rate limit" in body["reply"].lower()
    assert body["model_used"] == "gemini-3.5-flash-lite"


@pytest.mark.asyncio
async def test_assistant_strict_household_isolation_across_all_tools(
    api_client_factory: Callable[[], httpx.AsyncClient],
    household_a: tuple[Any, Any],
    household_b: tuple[Any, Any],
    system_categories: dict[str, Any],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Household B's companion tool calls MUST NEVER see Household A's data."""
    user_a, hh_a = household_a
    user_b, hh_b = household_b

    monkeypatch.setattr(settings, "gemini_api_key", "AIza-isolation-test-key")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    today = date.today()

    # Seed rich sensitive data exclusively in Household A
    conn_a = await make_connection(
        hh_a.id,
        user_a.id,
        institution_name="Alice Private Bank",
        status=ConnectionStatus.ACTIVE.value,
    )
    acc_a = await make_account(
        hh_a.id,
        connection_id=conn_a.id,
        name="Alice Vault Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("98765.4300"),
    )
    await make_transaction(
        acc_a.id,
        posted_date=today - timedelta(days=5),
        amount=Decimal("12500.0000"),
        merchant_name="SECRET ALICE PAYROLL",
        raw_description="SECRET ALICE PAYROLL INC",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )
    for days_ago in (40, 10):
        await make_transaction(
            acc_a.id,
            posted_date=today - timedelta(days=days_ago),
            amount=Decimal("-24.9900"),
            merchant_name="ALICE SECRET STREAMING",
            raw_description="ALICE SECRET STREAMING SUB",
            auto_category_id=system_categories["Phone & Subscriptions"].id,
            cash_flow_type=CashFlowType.EXPENSE.value,
        )

    # Seed completely distinct data in Household B
    conn_b = await make_connection(
        hh_b.id,
        user_b.id,
        institution_name="Bob Credit Union",
        status=ConnectionStatus.ACTIVE.value,
    )
    acc_b = await make_account(
        hh_b.id,
        connection_id=conn_b.id,
        name="Bob Everyday Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("1250.0000"),
    )
    for days_ago in (35, 5):
        await make_transaction(
            acc_b.id,
            posted_date=today - timedelta(days=days_ago),
            amount=Decimal("-15.0000"),
            merchant_name="Spotify Bob",
            raw_description="SPOTIFY BOB PLAN",
            auto_category_id=system_categories["Phone & Subscriptions"].id,
            cash_flow_type=CashFlowType.EXPENSE.value,
        )

    captured_tool_responses: dict[str, Any] = {}
    call_count = 0

    def _gemini_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        payload = json.loads(request.content.decode("utf-8"))

        if call_count == 1:
            # Even if a malicious/hallucinated tool call tries to pass Household A's ID,
            # the server MUST strictly inject Household B's ID from AuthContext!
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "get_onboarding_status",
                                            "args": {"household_id": str(hh_a.id)},
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "get_accounts_and_net_worth",
                                            "args": {"household_id": str(hh_a.id)},
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "get_cash_flow_summary",
                                            "args": {"household_id": str(hh_a.id)},
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "search_transactions",
                                            "args": {
                                                "search": "ALICE",
                                                "household_id": str(hh_a.id),
                                            },
                                        }
                                    },
                                    {
                                        "functionCall": {
                                            "name": "detect_recurring_charges",
                                            "args": {"household_id": str(hh_a.id)},
                                        }
                                    },
                                ],
                            }
                        }
                    ]
                },
            )

        tool_turn = payload["contents"][-1]
        for part in tool_turn["parts"]:
            fr = part["functionResponse"]
            captured_tool_responses[fr["name"]] = fr["response"]

        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": (
                                        "Your Bob Everyday Checking balance is **$1,250.00**, "
                                        "with Spotify Bob recurring at **$15.00/mo** (**$180.00/yr**)."
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client_b = api_client_factory()
    _authenticate_client(client_b, user_b.id, hh_b.id)
    url = f"{GEMINI_API_BASE_URL}/gemini-3.5-flash-lite:generateContent"

    with respx.mock(assert_all_called=True) as mock_gemini:
        mock_gemini.post(url).mock(side_effect=_gemini_handler)

        resp = await client_b.post(
            "/api/v1/assistant/chat",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": "Give me a full overview of my banks, net worth, cash flow, recurring bills, and search for ALICE.",
                    }
                ],
                "page_context": {"route": "/accounts"},
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert set(body["tools_used"]) == {
        "get_onboarding_status",
        "get_accounts_and_net_worth",
        "get_cash_flow_summary",
        "search_transactions",
        "detect_recurring_charges",
    }

    # Verify ZERO leakage of Household A across ALL 5 tool responses
    serialized_all = json.dumps(captured_tool_responses)
    assert "Alice" not in serialized_all
    assert "ALICE" not in serialized_all
    assert "98765.43" not in serialized_all
    assert "12500.00" not in serialized_all
    assert "24.99" not in serialized_all

    # Verify Household B's own data IS accurately returned
    onb = captured_tool_responses["get_onboarding_status"]
    assert onb["active_connection_count"] == 1
    assert onb["connections"][0]["institution_name"] == "Bob Credit Union"
    assert onb["account_count"] == 1

    acc_nw = captured_tool_responses["get_accounts_and_net_worth"]
    assert len(acc_nw["accounts"]) == 1
    assert acc_nw["accounts"][0]["name"] == "Bob Everyday Checking"
    assert acc_nw["net_worth"]["current_net_worth"] == "1250.00"

    cf = captured_tool_responses["get_cash_flow_summary"]
    assert cf["total_inflows"] == "0.00"
    assert cf["total_outflows"] == "15.00"

    tx_search = captured_tool_responses["search_transactions"]
    assert tx_search["total_returned"] == 0
    assert tx_search["transactions"] == []

    rec = captured_tool_responses["detect_recurring_charges"]
    assert rec["count"] == 1
    assert rec["recurring_charges"][0]["merchant"] == "Spotify Bob"
    assert rec["recurring_charges"][0]["average_amount"] == "15.00"
    assert rec["recurring_charges"][0]["cadence"] == "monthly"
    assert rec["recurring_charges"][0]["estimated_annual_cost"] == "180.00"
