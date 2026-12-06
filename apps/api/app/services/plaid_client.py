"""Plaid API client abstraction, real async HTTP client, and deterministic rich mock server."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.core.config import settings


class PlaidClientError(Exception):
    """Raised when Plaid returns a non-retryable API error."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        error_type: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.error_type = error_type
        self.status_code = status_code


class MutationDuringPaginationError(PlaidClientError):
    """Raised on Plaid's TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION error."""


class BasePlaidClient(ABC):
    """Abstract async interface for Plaid Transactions/Link/Webhooks operations."""

    @abstractmethod
    async def create_link_token(
        self,
        user_id: str,
        flow_type: str = "banking",
        access_token: str | None = None,
        webhook_url: str | None = None,
        country_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a Plaid Link token for banking, investments, or Update Mode."""

    @abstractmethod
    async def exchange_public_token(self, public_token: str) -> dict[str, Any]:
        """Exchange a Plaid Link public_token for an access_token and item_id."""

    @abstractmethod
    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        """Fetch accounts and live balances for a Plaid Item."""

    @abstractmethod
    async def transactions_sync(
        self,
        access_token: str,
        cursor: str = "",
        count: int = 500,
    ) -> dict[str, Any]:
        """Fetch incremental added/modified/removed transactions via /transactions/sync."""

    @abstractmethod
    async def remove_item(self, access_token: str) -> dict[str, Any]:
        """Revoke a Plaid Item via /item/remove to stop recurring billing."""

    @abstractmethod
    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        """Retrieve an ES256 JWK public key by kid from /webhook_verification_key/get."""

    async def get_investment_holdings(self, access_token: str) -> dict[str, Any]:
        """Fetch brokerage accounts, holdings, and securities via /investments/holdings/get."""
        raise NotImplementedError("get_investment_holdings is not implemented on this client")

    async def get_investment_transactions(
        self,
        access_token: str,
        start_date: str,
        end_date: str,
        count: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch brokerage activity via /investments/transactions/get with offset pagination."""
        raise NotImplementedError(
            "get_investment_transactions is not implemented on this client"
        )


class PlaidHttpClient(BasePlaidClient):
    """Real async httpx client for Plaid Sandbox and Production APIs."""

    BASE_URLS: dict[str, str] = {
        "sandbox": "https://sandbox.plaid.com",
        "production": "https://production.plaid.com",
    }

    def __init__(
        self,
        *,
        mode: str = "sandbox",
        client_id: str = "",
        secret: str = "",
        webhook_url: str = "",
        redirect_uri: str = "",
        country_codes: list[str] | None = None,
        transactions_days_requested: int | None = None,
        timeout: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if mode not in self.BASE_URLS:
            raise ValueError(f"Unsupported PlaidHttpClient mode: {mode!r}")
        self.mode = mode
        self.base_url = self.BASE_URLS[mode]
        self.client_id = client_id
        self.secret = secret
        self.webhook_url = webhook_url
        self.redirect_uri = redirect_uri
        resolved_codes = country_codes if country_codes is not None else settings.plaid_country_codes
        self.country_codes = [str(c).strip().upper() for c in resolved_codes if str(c).strip()] or ["US", "CA"]
        days = (
            transactions_days_requested
            if transactions_days_requested is not None
            else settings.plaid_transactions_days_requested
        )
        self.transactions_days_requested = max(1, min(int(days), 730))
        self._timeout = timeout
        self._external_client = http_client is not None
        self._http_client = http_client

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self._timeout,
                headers={"Content-Type": "application/json"},
            )
        return self._http_client

    async def aclose(self) -> None:
        """Close the internally managed AsyncClient if present."""
        if self._http_client is not None and not self._external_client:
            await self._http_client.aclose()
            self._http_client = None

    async def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = {
            "client_id": self.client_id,
            "secret": self.secret,
            **payload,
        }
        client = self._get_client()
        url = endpoint if client.base_url else f"{self.base_url}{endpoint}"
        try:
            response = await client.post(url, json=body)
        except httpx.HTTPError as exc:
            raise PlaidClientError(f"Plaid network error on {endpoint}: {exc}") from exc

        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code >= 400:
            error_code = data.get("error_code")
            error_type = data.get("error_type")
            error_message = (
                data.get("display_message")
                or data.get("error_message")
                or f"Plaid API error ({response.status_code}) on {endpoint}"
            )
            if error_code == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION":
                raise MutationDuringPaginationError(
                    error_message,
                    error_code=error_code,
                    error_type=error_type,
                    status_code=response.status_code,
                )
            raise PlaidClientError(
                error_message,
                error_code=error_code,
                error_type=error_type,
                status_code=response.status_code,
            )

        return data

    async def create_link_token(
        self,
        user_id: str,
        flow_type: str = "banking",
        access_token: str | None = None,
        webhook_url: str | None = None,
        country_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        effective_country_codes = (
            [str(c).strip().upper() for c in country_codes if str(c).strip()]
            if country_codes
            else list(self.country_codes)
        )
        payload: dict[str, Any] = {
            "user": {"client_user_id": str(user_id)},
            "client_name": "Coffer",
            "country_codes": effective_country_codes or ["US", "CA"],
            "language": "en",
        }
        effective_webhook = webhook_url or self.webhook_url
        if effective_webhook:
            payload["webhook"] = effective_webhook
        if self.redirect_uri:
            payload["redirect_uri"] = self.redirect_uri

        if access_token:
            # Plaid Link Update Mode: pass existing access_token without products
            payload["access_token"] = access_token
        elif flow_type == "investments":
            payload["products"] = ["investments"]
            payload["optional_products"] = ["transactions"]
            payload["transactions"] = {
                "days_requested": self.transactions_days_requested
            }
        else:
            payload["products"] = ["transactions"]
            payload["optional_products"] = ["investments"]
            payload["transactions"] = {
                "days_requested": self.transactions_days_requested
            }

        data = await self._post("/link/token/create", payload)
        return {
            "link_token": data["link_token"],
            "expiration": data.get("expiration", ""),
            "request_id": data.get("request_id", ""),
            "mode": self.mode,
        }

    async def exchange_public_token(self, public_token: str) -> dict[str, Any]:
        data = await self._post(
            "/item/public_token/exchange",
            {"public_token": public_token},
        )
        return {
            "access_token": data["access_token"],
            "item_id": data["item_id"],
            "request_id": data.get("request_id", ""),
        }

    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        data = await self._post("/accounts/get", {"access_token": access_token})
        return list(data.get("accounts", []))

    async def transactions_sync(
        self,
        access_token: str,
        cursor: str = "",
        count: int = 500,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "access_token": access_token,
            "cursor": cursor,
            "count": count,
            "options": {"include_personal_finance_category": True},
        }
        data = await self._post("/transactions/sync", payload)
        return {
            "accounts": data.get("accounts", []),
            "added": data.get("added", []),
            "modified": data.get("modified", []),
            "removed": data.get("removed", []),
            "next_cursor": data.get("next_cursor", cursor),
            "has_more": bool(data.get("has_more", False)),
            "transactions_update_status": data.get(
                "transactions_update_status", "HISTORICAL_UPDATE_COMPLETE"
            ),
            "request_id": data.get("request_id", ""),
        }

    async def remove_item(self, access_token: str) -> dict[str, Any]:
        return await self._post("/item/remove", {"access_token": access_token})

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        data = await self._post(
            "/webhook_verification_key/get",
            {"key_id": key_id},
        )
        key = data.get("key")
        if not isinstance(key, dict):
            raise PlaidClientError(
                f"Plaid did not return a JWK for key_id={key_id!r}",
                error_code="INVALID_WEBHOOK_VERIFICATION_KEY_ID",
            )
        return key

    async def get_investment_holdings(self, access_token: str) -> dict[str, Any]:
        data = await self._post(
            "/investments/holdings/get",
            {"access_token": access_token},
        )
        return {
            "accounts": list(data.get("accounts", [])),
            "holdings": list(data.get("holdings", [])),
            "securities": list(data.get("securities", [])),
            "request_id": data.get("request_id", ""),
        }

    async def get_investment_transactions(
        self,
        access_token: str,
        start_date: str,
        end_date: str,
        count: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "access_token": access_token,
            "start_date": start_date,
            "end_date": end_date,
            "options": {"count": count, "offset": offset},
        }
        data = await self._post("/investments/transactions/get", payload)
        return {
            "accounts": list(data.get("accounts", [])),
            "securities": list(data.get("securities", [])),
            "investment_transactions": list(data.get("investment_transactions", [])),
            "total_investment_transactions": int(
                data.get("total_investment_transactions", 0)
            ),
            "request_id": data.get("request_id", ""),
        }


class MockPlaidClient(BasePlaidClient):
    """Deterministic realistic mock Plaid server for PLAID_MODE=mock local dev & tests.

    Emits authentic Plaid PFCv2 fields and Plaid raw amount signs (+outflow, -inflow)
    so downstream sign inversion, transfer pairing, and categorization are fully exercised.
    """

    INSTITUTION_PROFILES: dict[str, dict[str, str]] = {
        "chase": {"institution_id": "ins_56", "institution_name": "Chase"},
        "amex": {"institution_id": "ins_10", "institution_name": "American Express"},
        "bofa": {"institution_id": "ins_127989", "institution_name": "Bank of America"},
        "vanguard": {"institution_id": "ins_115617", "institution_name": "Vanguard"},
    }

    DEFAULT_MOCK_JWK: dict[str, Any] = {
        "alg": "ES256",
        "crv": "P-256",
        "kid": "mock-plaid-jwk-1",
        "kty": "EC",
        "use": "sig",
        "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
        "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0",
    }

    def __init__(
        self,
        *,
        reference_date: date | None = None,
        page_size: int = 100,
        webhook_keys: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._reference_date = reference_date
        self._page_size = max(1, page_size)
        self._webhook_keys: dict[str, dict[str, Any]] = dict(webhook_keys or {})
        self.removed_tokens: set[str] = set()

    def _today(self) -> date:
        return self._reference_date or datetime.now(timezone.utc).date()

    @staticmethod
    def _detect_profile_key(token: str) -> str:
        lowered = token.lower()
        if "amex" in lowered or "american" in lowered or "ins_10" in lowered:
            return "amex"
        if "bofa" in lowered or "boa" in lowered or "america" in lowered or "ins_127989" in lowered:
            return "bofa"
        if (
            "vanguard" in lowered
            or "invest" in lowered
            or "brokerage" in lowered
            or "ins_115616" in lowered
            or "ins_115617" in lowered
        ):
            return "vanguard"
        return "chase"

    @staticmethod
    def _token_suffix(seed: str) -> str:
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]

    def _extract_profile_and_suffix(self, access_token: str) -> tuple[str, str]:
        profile_key = self._detect_profile_key(access_token)
        parts = access_token.split("-")
        if len(parts) >= 4 and parts[0] == "access" and parts[1] == "mock":
            return profile_key, parts[-1]
        return profile_key, self._token_suffix(access_token)

    async def create_link_token(
        self,
        user_id: str,
        flow_type: str = "banking",
        access_token: str | None = None,
        webhook_url: str | None = None,
        country_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        expiration = (
            datetime.now(timezone.utc) + timedelta(hours=4)
        ).isoformat().replace("+00:00", "Z")
        suffix = self._token_suffix(f"{user_id}:{flow_type}:{access_token or 'new'}")
        mode_tag = "update" if access_token else flow_type
        return {
            "link_token": f"link-mock-{mode_tag}-{suffix}",
            "expiration": expiration,
            "request_id": f"mock-req-link-{suffix}",
            "mode": "mock",
        }

    async def exchange_public_token(self, public_token: str) -> dict[str, Any]:
        profile_key = self._detect_profile_key(public_token)
        profile = self.INSTITUTION_PROFILES[profile_key]
        suffix = self._token_suffix(public_token)
        return {
            "access_token": f"access-mock-{profile_key}-{suffix}",
            "item_id": f"item-mock-{profile_key}-{suffix}",
            "institution_id": profile["institution_id"],
            "institution_name": profile["institution_name"],
            "request_id": f"mock-req-exchange-{suffix}",
        }

    def _build_accounts(self, access_token: str) -> list[dict[str, Any]]:
        profile_key, suffix = self._extract_profile_and_suffix(access_token)

        if profile_key == "amex":
            return [
                {
                    "account_id": f"acc-mock-{suffix}-amex-gold",
                    "name": "Amex Gold Card",
                    "official_name": "American Express Gold Card",
                    "mask": "3004",
                    "type": "credit",
                    "subtype": "credit card",
                    "balances": {
                        "current": 1420.50,
                        "available": 13579.50,
                        "limit": 15000.00,
                        "iso_currency_code": "USD",
                    },
                },
                {
                    "account_id": f"acc-mock-{suffix}-amex-sav",
                    "name": "Amex High Yield Savings",
                    "official_name": "American Express National Bank HYSA",
                    "mask": "8821",
                    "type": "depository",
                    "subtype": "savings",
                    "balances": {
                        "current": 18750.00,
                        "available": 18750.00,
                        "limit": None,
                        "iso_currency_code": "USD",
                    },
                },
            ]

        if profile_key == "bofa":
            return [
                {
                    "account_id": f"acc-mock-{suffix}-bofa-chk",
                    "name": "BofA Advantage Plus Checking",
                    "official_name": "Bank of America Advantage Plus Banking",
                    "mask": "5510",
                    "type": "depository",
                    "subtype": "checking",
                    "balances": {
                        "current": 8320.15,
                        "available": 8320.15,
                        "limit": None,
                        "iso_currency_code": "USD",
                    },
                },
                {
                    "account_id": f"acc-mock-{suffix}-bofa-cc",
                    "name": "BofA Customized Cash Rewards",
                    "official_name": "Bank of America Customized Cash Rewards Visa",
                    "mask": "2209",
                    "type": "credit",
                    "subtype": "credit card",
                    "balances": {
                        "current": 890.25,
                        "available": 9109.75,
                        "limit": 10000.00,
                        "iso_currency_code": "USD",
                    },
                },
            ]

        if profile_key == "vanguard":
            return [
                {
                    "account_id": f"acc-mock-{suffix}-van-brok",
                    "name": "Vanguard Individual Brokerage",
                    "official_name": "Vanguard Brokerage Account",
                    "mask": "6142",
                    "type": "investment",
                    "subtype": "brokerage",
                    "balances": {
                        "current": 84500.00,
                        "available": 3000.00,
                        "limit": None,
                        "iso_currency_code": "USD",
                    },
                },
                {
                    "account_id": f"acc-mock-{suffix}-van-ira",
                    "name": "Vanguard Roth IRA",
                    "official_name": "Vanguard Roth IRA Brokerage",
                    "mask": "6199",
                    "type": "investment",
                    "subtype": "ira",
                    "balances": {
                        "current": 41200.00,
                        "available": 2200.00,
                        "limit": None,
                        "iso_currency_code": "USD",
                    },
                },
                {
                    "account_id": f"acc-mock-{suffix}-van-401k",
                    "name": "Vanguard 401(k) Plan",
                    "official_name": "Vanguard Employer 401(k) Retirement Plan",
                    "mask": "6240",
                    "type": "investment",
                    "subtype": "401k",
                    "balances": {
                        "current": 32400.00,
                        "available": 0.00,
                        "limit": None,
                        "iso_currency_code": "USD",
                    },
                },
            ]

        # Default: Chase (Checking + Savings + Sapphire Preferred Credit Card)
        return [
            {
                "account_id": f"acc-mock-{suffix}-chase-chk",
                "name": "Chase Total Checking",
                "official_name": "Chase Total Checking Account",
                "mask": "4821",
                "type": "depository",
                "subtype": "checking",
                "balances": {
                    "current": 14850.42,
                    "available": 14620.42,
                    "limit": None,
                    "iso_currency_code": "USD",
                },
            },
            {
                "account_id": f"acc-mock-{suffix}-chase-sav",
                "name": "Chase Premier Savings",
                "official_name": "Chase Premier Savings Account",
                "mask": "9014",
                "type": "depository",
                "subtype": "savings",
                "balances": {
                    "current": 32400.00,
                    "available": 32400.00,
                    "limit": None,
                    "iso_currency_code": "USD",
                },
            },
            {
                "account_id": f"acc-mock-{suffix}-chase-cc",
                "name": "Chase Sapphire Preferred",
                "official_name": "Chase Sapphire Preferred Visa Signature",
                "mask": "7319",
                "type": "credit",
                "subtype": "credit card",
                "balances": {
                    "current": 2145.80,
                    "available": 17854.20,
                    "limit": 20000.00,
                    "iso_currency_code": "USD",
                },
            },
        ]

    def _build_transactions(self, access_token: str) -> list[dict[str, Any]]:
        """Generate 6 months of realistic transactions in Plaid raw sign (+outflow, -inflow)."""
        accounts = self._build_accounts(access_token)
        profile_key, suffix = self._extract_profile_and_suffix(access_token)
        today = self._today()

        # Resolve primary checking, savings, and credit accounts for this profile
        checking_acc = next(
            (a for a in accounts if a.get("subtype") == "checking"),
            accounts[0],
        )
        savings_acc = next(
            (a for a in accounts if a.get("subtype") == "savings"),
            None,
        )
        credit_acc = next(
            (a for a in accounts if a.get("type") == "credit"),
            checking_acc,
        )

        txs: list[dict[str, Any]] = []
        seq = 0

        def add_tx(
            *,
            account_id: str,
            tx_date: date,
            amount_plaid: float,
            name: str,
            merchant_name: str | None,
            pfc_primary: str,
            pfc_detailed: str,
            pending: bool = False,
            authorized_offset_days: int = 1,
        ) -> None:
            nonlocal seq
            seq += 1
            auth_date = tx_date - timedelta(days=authorized_offset_days)
            txs.append(
                {
                    "transaction_id": f"tx-mock-{suffix}-{seq:04d}",
                    "account_id": account_id,
                    "amount": round(amount_plaid, 2),
                    "iso_currency_code": "USD",
                    "unofficial_currency_code": None,
                    "date": tx_date.isoformat(),
                    "authorized_date": auth_date.isoformat(),
                    "name": name,
                    "merchant_name": merchant_name,
                    "pending": pending,
                    "pending_transaction_id": None,
                    "payment_channel": "online" if pending else "in store",
                    "personal_finance_category": {
                        "primary": pfc_primary,
                        "detailed": pfc_detailed,
                        "confidence_level": "VERY_HIGH",
                    },
                }
            )

        # Build 6 months of history (months_ago = 0..5)
        for month_idx in range(6):
            # Compute target year/month cleanly without external dependencies
            year = today.year
            month = today.month - month_idx
            while month <= 0:
                month += 12
                year -= 1

            def safe_date(day: int) -> date | None:
                d = date(year, month, min(day, 28))
                if d > today:
                    return None
                return d

            if profile_key == "vanguard":
                # Monthly brokerage contribution & quarterly dividend
                contrib_dt = safe_date(5)
                if contrib_dt:
                    add_tx(
                        account_id=accounts[0]["account_id"],
                        tx_date=contrib_dt,
                        amount_plaid=-1500.00,  # Inflow into brokerage
                        name="ACH ELECTRONIC CONTRIBUTION",
                        merchant_name="Vanguard",
                        pfc_primary="TRANSFER_IN",
                        pfc_detailed="TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS",
                    )
                div_dt = safe_date(22)
                if div_dt and month % 3 == 0:
                    add_tx(
                        account_id=accounts[0]["account_id"],
                        tx_date=div_dt,
                        amount_plaid=-312.45,
                        name="VTI VANGUARD TOTAL STOCK MKT DIVIDEND",
                        merchant_name="Vanguard",
                        pfc_primary="INCOME",
                        pfc_detailed="INCOME_DIVIDENDS",
                    )
                continue

            # 1. Bi-weekly salary payroll inflows (-4250.00 Plaid raw -> +4250.00 normalized)
            if checking_acc.get("type") == "depository":
                for pay_day in (1, 15):
                    dt = safe_date(pay_day)
                    if dt:
                        add_tx(
                            account_id=checking_acc["account_id"],
                            tx_date=dt,
                            amount_plaid=-4250.00,
                            name="ACME CORP PAYROLL DIRECT DEP",
                            merchant_name="Acme Corp Payroll",
                            pfc_primary="INCOME",
                            pfc_detailed="INCOME_WAGES",
                            authorized_offset_days=0,
                        )

                # 2. Monthly Rent (+2450.00 Plaid raw -> -2450.00 normalized)
                rent_dt = safe_date(2)
                if rent_dt:
                    add_tx(
                        account_id=checking_acc["account_id"],
                        tx_date=rent_dt,
                        amount_plaid=2450.00,
                        name="AVALON BAY APARTMENTS RENT ACH",
                        merchant_name="Avalon Bay Apartments",
                        pfc_primary="RENT_AND_UTILITIES",
                        pfc_detailed="RENT_AND_UTILITIES_RENT",
                        authorized_offset_days=0,
                    )

                # 3. Monthly Utilities (Electric & Internet)
                elec_dt = safe_date(8)
                if elec_dt:
                    elec_amt = 128.40 + (month_idx % 3) * 14.50
                    add_tx(
                        account_id=checking_acc["account_id"],
                        tx_date=elec_dt,
                        amount_plaid=elec_amt,
                        name="CON EDISON ELECTRIC BILL PAY",
                        merchant_name="Con Edison",
                        pfc_primary="RENT_AND_UTILITIES",
                        pfc_detailed="RENT_AND_UTILITIES_GAS_AND_ELECTRICITY",
                    )

                net_dt = safe_date(11)
                if net_dt:
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=net_dt,
                        amount_plaid=79.99,
                        name="COMCAST XFINITY INTERNET",
                        merchant_name="Xfinity",
                        pfc_primary="RENT_AND_UTILITIES",
                        pfc_detailed="RENT_AND_UTILITIES_INTERNET_AND_CABLE",
                    )

            # 4. Groceries (Whole Foods & Trader Joe's, 4x per month)
            grocery_schedule = [
                (4, "WHOLE FOODS MARKET #1024", "Whole Foods Market", 142.35 + month_idx * 4.10),
                (10, "TRADER JOE'S #142", "Trader Joe's", 88.64 + (month_idx % 2) * 9.25),
                (17, "WHOLE FOODS MARKET #1024", "Whole Foods Market", 156.80 - month_idx * 2.50),
                (24, "TRADER JOE'S #142", "Trader Joe's", 94.18 + month_idx * 3.00),
            ]
            for g_day, g_desc, g_merch, g_amt in grocery_schedule:
                dt = safe_date(g_day)
                if dt:
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=dt,
                        amount_plaid=g_amt,
                        name=g_desc,
                        merchant_name=g_merch,
                        pfc_primary="FOOD_AND_DRINK",
                        pfc_detailed="FOOD_AND_DRINK_GROCERIES",
                    )

            # 5. Dining & Coffee
            dining_schedule = [
                (3, "BLUE BOTTLE COFFEE", "Blue Bottle Coffee", 7.45, "FOOD_AND_DRINK_COFFEE"),
                (7, "SWEETGREEN BOWLS", "Sweetgreen", 18.90, "FOOD_AND_DRINK_FAST_FOOD"),
                (13, "OSTERIA MOZZA DINING", "Osteria Mozza", 118.50 + month_idx * 5.0, "FOOD_AND_DRINK_RESTAURANT"),
                (19, "BLUE BOTTLE COFFEE", "Blue Bottle Coffee", 6.85, "FOOD_AND_DRINK_COFFEE"),
                (23, "CHIPOTLE MEXICAN GRILL", "Chipotle", 16.40, "FOOD_AND_DRINK_FAST_FOOD"),
            ]
            for d_day, d_desc, d_merch, d_amt, d_detail in dining_schedule:
                dt = safe_date(d_day)
                if dt:
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=dt,
                        amount_plaid=d_amt,
                        name=d_desc,
                        merchant_name=d_merch,
                        pfc_primary="FOOD_AND_DRINK",
                        pfc_detailed=d_detail,
                    )

            # 6. Subscriptions & Fitness
            sub_schedule = [
                (6, "NETFLIX.COM", "Netflix", 22.99, "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
                (12, "SPOTIFY USA", "Spotify", 11.99, "ENTERTAINMENT", "ENTERTAINMENT_MUSIC_AND_AUDIO"),
                (14, "EQUINOX FITNESS CLUB", "Equinox", 210.00, "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"),
            ]
            for s_day, s_desc, s_merch, s_amt, s_prim, s_det in sub_schedule:
                dt = safe_date(s_day)
                if dt:
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=dt,
                        amount_plaid=s_amt,
                        name=s_desc,
                        merchant_name=s_merch,
                        pfc_primary=s_prim,
                        pfc_detailed=s_det,
                    )

            # 7. Shopping & Transportation
            var_schedule = [
                (9, "UBER TRIP HELP.UBER.COM", "Uber", 28.40 + month_idx * 2.15, "TRANSPORTATION", "TRANSPORTATION_TAXIS_AND_RIDE_SHARES"),
                (16, "AMZN MKTP US*2K91A", "Amazon", 64.95 + (month_idx % 3) * 22.00, "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES"),
                (21, "SHELL OIL 574421", "Shell", 52.30, "TRANSPORTATION", "TRANSPORTATION_GAS"),
            ]
            for v_day, v_desc, v_merch, v_amt, v_prim, v_det in var_schedule:
                dt = safe_date(v_day)
                if dt:
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=dt,
                        amount_plaid=v_amt,
                        name=v_desc,
                        merchant_name=v_merch,
                        pfc_primary=v_prim,
                        pfc_detailed=v_det,
                    )

            # 8. Internal Transfer: Checking -> Savings (2 days apart, exact opposite signs)
            if savings_acc is not None and checking_acc["account_id"] != savings_acc["account_id"]:
                xfer_out_dt = safe_date(18)
                xfer_in_dt = safe_date(20)
                if xfer_out_dt and xfer_in_dt:
                    add_tx(
                        account_id=checking_acc["account_id"],
                        tx_date=xfer_out_dt,
                        amount_plaid=1000.00,  # Outflow from checking
                        name="ONLINE TRANSFER TO SAVINGS",
                        merchant_name=None,
                        pfc_primary="TRANSFER_OUT",
                        pfc_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER",
                        authorized_offset_days=0,
                    )
                    add_tx(
                        account_id=savings_acc["account_id"],
                        tx_date=xfer_in_dt,
                        amount_plaid=-1000.00,  # Inflow to savings 2 days later
                        name="ONLINE TRANSFER FROM CHECKING",
                        merchant_name=None,
                        pfc_primary="TRANSFER_IN",
                        pfc_detailed="TRANSFER_IN_ACCOUNT_TRANSFER",
                        authorized_offset_days=0,
                    )

            # 9. Credit Card Payment: Checking -> Credit Card (2 days apart, exact opposite signs)
            if (
                checking_acc["account_id"] != credit_acc["account_id"]
                and credit_acc.get("type") == "credit"
            ):
                cc_out_dt = safe_date(25)
                cc_in_dt = safe_date(27)
                if cc_out_dt and cc_in_dt:
                    add_tx(
                        account_id=checking_acc["account_id"],
                        tx_date=cc_out_dt,
                        amount_plaid=1500.00,  # Outflow from checking
                        name="CHASE CREDIT CRD AUTOPAY",
                        merchant_name="Chase Card Services",
                        pfc_primary="LOAN_PAYMENTS",
                        pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
                        authorized_offset_days=0,
                    )
                    add_tx(
                        account_id=credit_acc["account_id"],
                        tx_date=cc_in_dt,
                        amount_plaid=-1500.00,  # Inflow payment on credit card 2 days later
                        name="PAYMENT THANK YOU - AUTOPAY",
                        merchant_name="Chase Card Services",
                        pfc_primary="LOAN_PAYMENTS",
                        pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
                        authorized_offset_days=0,
                    )

        # 10. One realistic pending transaction on the primary card/account
        add_tx(
            account_id=credit_acc["account_id"],
            tx_date=today,
            amount_plaid=54.00,
            name="SHELL SERVICE STATION PENDING",
            merchant_name="Shell",
            pfc_primary="TRANSPORTATION",
            pfc_detailed="TRANSPORTATION_GAS",
            pending=True,
            authorized_offset_days=0,
        )

        # Deterministic chronological order (newest first, like Plaid)
        txs.sort(key=lambda item: (item["date"], item["transaction_id"]), reverse=True)
        return txs

    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        if access_token in self.removed_tokens:
            raise PlaidClientError(
                "Item has been removed",
                error_code="ITEM_NOT_FOUND",
                error_type="ITEM_ERROR",
                status_code=400,
            )
        return self._build_accounts(access_token)

    async def transactions_sync(
        self,
        access_token: str,
        cursor: str = "",
        count: int = 500,
    ) -> dict[str, Any]:
        if access_token in self.removed_tokens:
            raise PlaidClientError(
                "Item has been removed",
                error_code="ITEM_NOT_FOUND",
                error_type="ITEM_ERROR",
                status_code=400,
            )

        accounts = self._build_accounts(access_token)
        all_txs = self._build_transactions(access_token)
        total = len(all_txs)

        # Parse offset from mock cursor
        if not cursor:
            offset = 0
        elif cursor.startswith("mock_cursor_complete_"):
            return {
                "accounts": accounts,
                "added": [],
                "modified": [],
                "removed": [],
                "next_cursor": cursor,
                "has_more": False,
                "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE",
                "request_id": "mock-req-sync-noop",
            }
        elif cursor.startswith("mock_cursor_page_"):
            try:
                offset = int(cursor.removeprefix("mock_cursor_page_"))
            except ValueError:
                offset = 0
        else:
            offset = total

        effective_page_size = min(max(1, count), self._page_size)
        page_items = all_txs[offset : offset + effective_page_size]
        next_offset = offset + len(page_items)
        has_more = next_offset < total

        next_cursor = (
            f"mock_cursor_page_{next_offset}"
            if has_more
            else f"mock_cursor_complete_{total}"
        )

        return {
            "accounts": accounts,
            "added": page_items,
            "modified": [],
            "removed": [],
            "next_cursor": next_cursor,
            "has_more": has_more,
            "transactions_update_status": (
                "HISTORICAL_UPDATE_COMPLETE" if not has_more else "INITIAL_UPDATE_COMPLETE"
            ),
            "request_id": f"mock-req-sync-{offset}",
        }

    async def remove_item(self, access_token: str) -> dict[str, Any]:
        self.removed_tokens.add(access_token)
        return {"request_id": f"mock-req-remove-{self._token_suffix(access_token)}"}

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        if key_id in self._webhook_keys:
            return self._webhook_keys[key_id]
        return {**self.DEFAULT_MOCK_JWK, "kid": key_id}

    def _build_investment_dataset(
        self, access_token: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Build deterministic mock investment accounts, securities, and holdings."""
        _, suffix = self._extract_profile_and_suffix(access_token)
        today = self._today()
        price_as_of = today.isoformat()

        inv_accounts = [
            {
                "account_id": f"acc-mock-{suffix}-van-brok",
                "name": "Vanguard Individual Brokerage",
                "official_name": "Vanguard Brokerage Account",
                "mask": "6142",
                "type": "investment",
                "subtype": "brokerage",
                "balances": {
                    "current": 84500.00,
                    "available": 3000.00,
                    "limit": None,
                    "iso_currency_code": "USD",
                },
            },
            {
                "account_id": f"acc-mock-{suffix}-van-ira",
                "name": "Vanguard Roth IRA",
                "official_name": "Vanguard Roth IRA Brokerage",
                "mask": "6199",
                "type": "investment",
                "subtype": "ira",
                "balances": {
                    "current": 41200.00,
                    "available": 2200.00,
                    "limit": None,
                    "iso_currency_code": "USD",
                },
            },
            {
                "account_id": f"acc-mock-{suffix}-van-401k",
                "name": "Vanguard 401(k) Plan",
                "official_name": "Vanguard Employer 401(k) Retirement Plan",
                "mask": "6240",
                "type": "investment",
                "subtype": "401k",
                "balances": {
                    "current": 32400.00,
                    "available": 0.00,
                    "limit": None,
                    "iso_currency_code": "USD",
                },
            },
        ]

        securities = [
            {
                "security_id": "sec-mock-voo",
                "ticker_symbol": "VOO",
                "cusip": "922908363",
                "isin": "US9229083632",
                "name": "Vanguard S&P 500 ETF",
                "type": "etf",
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
                "close_price": 520.00,
                "close_price_as_of": price_as_of,
            },
            {
                "security_id": "sec-mock-aapl",
                "ticker_symbol": "AAPL",
                "cusip": "037833100",
                "isin": "US0378331005",
                "name": "Apple Inc.",
                "type": "equity",
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
                "close_price": 225.00,
                "close_price_as_of": price_as_of,
            },
            {
                "security_id": "sec-mock-spaxx",
                "ticker_symbol": "SPAXX",
                "cusip": "31617H102",
                "isin": None,
                "name": "Fidelity Government Money Market",
                "type": "cash",
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
                "close_price": 1.00,
                "close_price_as_of": price_as_of,
            },
            {
                "security_id": "sec-mock-btc",
                "ticker_symbol": "BTC",
                "cusip": None,
                "isin": None,
                "name": "Bitcoin",
                "type": "cryptocurrency",
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
                "close_price": 92000.00,
                "close_price_as_of": price_as_of,
            },
            {
                "security_id": "sec-mock-vfiax",
                "ticker_symbol": "VFIAX",
                "cusip": "922908710",
                "isin": "US9229087104",
                "name": "Vanguard 500 Index Fund Admiral Shares",
                "type": "mutual fund",
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
                "close_price": 540.00,
                "close_price_as_of": price_as_of,
            },
        ]

        brok_id = inv_accounts[0]["account_id"]
        ira_id = inv_accounts[1]["account_id"]
        k401_id = inv_accounts[2]["account_id"]

        holdings = [
            {
                "account_id": brok_id,
                "security_id": "sec-mock-voo",
                "institution_price": 520.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 52000.00,
                "cost_basis": 41500.00,
                "quantity": 100.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": brok_id,
                "security_id": "sec-mock-aapl",
                "institution_price": 225.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 18000.00,
                "cost_basis": 14400.00,
                "quantity": 80.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": brok_id,
                "security_id": "sec-mock-btc",
                "institution_price": 92000.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 11500.00,
                "cost_basis": 7800.00,
                "quantity": 0.125,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": brok_id,
                "security_id": "sec-mock-spaxx",
                "institution_price": 1.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 3000.00,
                "cost_basis": 3000.00,
                "quantity": 3000.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": ira_id,
                "security_id": "sec-mock-voo",
                "institution_price": 520.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 39000.00,
                "cost_basis": 31000.00,
                "quantity": 75.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": ira_id,
                "security_id": "sec-mock-spaxx",
                "institution_price": 1.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 2200.00,
                "cost_basis": 2200.00,
                "quantity": 2200.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
            {
                "account_id": k401_id,
                "security_id": "sec-mock-vfiax",
                "institution_price": 540.00,
                "institution_price_as_of": price_as_of,
                "institution_value": 32400.00,
                "cost_basis": None,
                "quantity": 60.0,
                "iso_currency_code": "USD",
                "unofficial_currency_code": None,
            },
        ]

        return inv_accounts, securities, holdings

    def _build_investment_transactions(
        self,
        access_token: str,
        inv_accounts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Generate realistic brokerage trades, dividends, interest, and fees in Plaid raw signs."""
        _, suffix = self._extract_profile_and_suffix(access_token)
        today = self._today()
        brok_id = inv_accounts[0]["account_id"]
        ira_id = inv_accounts[1]["account_id"]
        k401_id = inv_accounts[2]["account_id"]

        # Plaid raw signs: +outflow (buy, fee), -inflow (sell, dividend, interest)
        templates: list[dict[str, Any]] = [
            {
                "id_suffix": "buy-voo-1",
                "account_id": brok_id,
                "security_id": "sec-mock-voo",
                "days_ago": 15,
                "name": "BUY VOO VANGUARD S&P 500 ETF",
                "type": "buy",
                "subtype": "buy",
                "quantity": 10.0,
                "price": 520.00,
                "fees": 0.00,
                "amount": 5200.00,
            },
            {
                "id_suffix": "div-voo-q4",
                "account_id": brok_id,
                "security_id": "sec-mock-voo",
                "days_ago": 20,
                "name": "VOO QUARTERLY DIVIDEND",
                "type": "cash",
                "subtype": "dividend",
                "quantity": 0.0,
                "price": 0.00,
                "fees": 0.00,
                "amount": -245.60,
            },
            {
                "id_suffix": "int-spaxx-1",
                "account_id": brok_id,
                "security_id": "sec-mock-spaxx",
                "days_ago": 25,
                "name": "SPAXX MONEY MARKET INTEREST",
                "type": "cash",
                "subtype": "interest",
                "quantity": 0.0,
                "price": 0.00,
                "fees": 0.00,
                "amount": -18.40,
            },
            {
                "id_suffix": "sell-aapl-1",
                "account_id": brok_id,
                "security_id": "sec-mock-aapl",
                "days_ago": 40,
                "name": "SELL AAPL APPLE INC",
                "type": "sell",
                "subtype": "sell",
                "quantity": -10.0,
                "price": 225.00,
                "fees": 0.00,
                "amount": -2250.00,
            },
            {
                "id_suffix": "fee-mgmt-1",
                "account_id": k401_id,
                "security_id": None,
                "days_ago": 55,
                "name": "401K PLAN RECORDKEEPING FEE",
                "type": "fee",
                "subtype": "management fee",
                "quantity": 0.0,
                "price": 0.00,
                "fees": 25.00,
                "amount": 25.00,
            },
            {
                "id_suffix": "buy-vfiax-1",
                "account_id": k401_id,
                "security_id": "sec-mock-vfiax",
                "days_ago": 60,
                "name": "401K CONTRIBUTION BUY VFIAX",
                "type": "buy",
                "subtype": "buy",
                "quantity": 5.0,
                "price": 540.00,
                "fees": 0.00,
                "amount": 2700.00,
            },
            {
                "id_suffix": "div-voo-ira-q3",
                "account_id": ira_id,
                "security_id": "sec-mock-voo",
                "days_ago": 110,
                "name": "VOO ROTH IRA DIVIDEND",
                "type": "cash",
                "subtype": "dividend",
                "quantity": 0.0,
                "price": 0.00,
                "fees": 0.00,
                "amount": -168.75,
            },
            {
                "id_suffix": "buy-btc-1",
                "account_id": brok_id,
                "security_id": "sec-mock-btc",
                "days_ago": 140,
                "name": "BUY BTC BITCOIN",
                "type": "buy",
                "subtype": "buy",
                "quantity": 0.05,
                "price": 84000.00,
                "fees": 15.00,
                "amount": 4215.00,
            },
        ]

        rows: list[dict[str, Any]] = []
        for item in templates:
            tx_date = today - timedelta(days=int(item["days_ago"]))
            rows.append(
                {
                    "investment_transaction_id": f"invtx-mock-{suffix}-{item['id_suffix']}",
                    "account_id": item["account_id"],
                    "security_id": item["security_id"],
                    "date": tx_date.isoformat(),
                    "name": item["name"],
                    "type": item["type"],
                    "subtype": item["subtype"],
                    "quantity": item["quantity"],
                    "price": item["price"],
                    "fees": item["fees"],
                    "amount": item["amount"],
                    "iso_currency_code": "USD",
                    "unofficial_currency_code": None,
                }
            )
        rows.sort(
            key=lambda r: (r["date"], r["investment_transaction_id"]),
            reverse=True,
        )
        return rows

    async def get_investment_holdings(self, access_token: str) -> dict[str, Any]:
        if access_token in self.removed_tokens:
            raise PlaidClientError(
                "Item has been removed",
                error_code="ITEM_NOT_FOUND",
                error_type="ITEM_ERROR",
                status_code=400,
            )
        if "no-invest" in access_token.lower() or "banking-only" in access_token.lower():
            raise PlaidClientError(
                "Investments product is not enabled for this item",
                error_code="PRODUCTS_NOT_SUPPORTED",
                error_type="ITEM_ERROR",
                status_code=400,
            )
        inv_accounts, securities, holdings = self._build_investment_dataset(access_token)
        return {
            "accounts": inv_accounts,
            "holdings": holdings,
            "securities": securities,
            "request_id": f"mock-req-inv-holdings-{self._token_suffix(access_token)}",
        }

    async def get_investment_transactions(
        self,
        access_token: str,
        start_date: str,
        end_date: str,
        count: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        if access_token in self.removed_tokens:
            raise PlaidClientError(
                "Item has been removed",
                error_code="ITEM_NOT_FOUND",
                error_type="ITEM_ERROR",
                status_code=400,
            )
        if "no-invest" in access_token.lower() or "banking-only" in access_token.lower():
            raise PlaidClientError(
                "Investments product is not enabled for this item",
                error_code="PRODUCTS_NOT_SUPPORTED",
                error_type="ITEM_ERROR",
                status_code=400,
            )
        inv_accounts, securities, _ = self._build_investment_dataset(access_token)
        all_rows = self._build_investment_transactions(access_token, inv_accounts)

        filtered = [
            row
            for row in all_rows
            if start_date <= row["date"] <= end_date
        ]
        safe_offset = max(0, int(offset))
        safe_count = max(1, int(count))
        page = filtered[safe_offset : safe_offset + safe_count]

        return {
            "accounts": inv_accounts,
            "securities": securities,
            "investment_transactions": page,
            "total_investment_transactions": len(filtered),
            "request_id": f"mock-req-inv-txs-{self._token_suffix(access_token)}-{safe_offset}",
        }


def get_plaid_client() -> BasePlaidClient:
    """Return MockPlaidClient in mock mode or PlaidHttpClient in sandbox/production."""
    if settings.plaid_mode == "mock":
        return MockPlaidClient()
    return PlaidHttpClient(
        mode=settings.plaid_mode,
        client_id=settings.plaid_client_id,
        secret=settings.plaid_secret,
        webhook_url=settings.plaid_webhook_url,
        redirect_uri=settings.plaid_redirect_uri,
        country_codes=settings.plaid_country_codes,
        transactions_days_requested=settings.plaid_transactions_days_requested,
    )
