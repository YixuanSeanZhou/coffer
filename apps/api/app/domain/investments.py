"""Investment portfolio analytics and brokerage activity ledger queries.

All currency arithmetic uses exact `Decimal` with strict household isolation
and nullable cost-basis awareness (e.g. employer 401(k) positions lacking cost basis).
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.account_classification import is_cd_account
from app.domain.currency import normalize_currency, resolve_investment_currency
from app.models.account import Account
from app.models.base import utcnow
from app.models.enums import AccountType, CashFlowType, InvestmentTxType, SecurityAssetClass
from app.models.institution import InstitutionConnection
from app.models.investment import Holding, InvestmentTransaction, Security
from app.models.transaction import Transaction

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_EIGHT_DP = Decimal("0.00000001")
_HUNDRED = Decimal("100")

_PASSIVE_INCOME_SUBTYPES = (
    "dividend",
    "interest",
    "long-term capital gain",
    "short-term capital gain",
    "qualified dividend",
    "non-qualified dividend",
)

_RETIREMENT_SUBTYPES = frozenset(
    {
        "401k",
        "401a",
        "403b",
        "457b",
        "ira",
        "roth",
        "roth 401k",
        "roth_401k",
        "roth ira",
        "roth_ira",
        "sep ira",
        "sep_ira",
        "simple ira",
        "simple_ira",
        "sarsep",
        "keogh",
        "pension",
        "profit sharing plan",
        "tsp",
        "rrsp",
        "rrif",
        "lira",
        "lif",
        "retirement",
    }
)

_RETIREMENT_NAME_RE = re.compile(
    r"\b(401\s*\(?k\)?|401\s*\(?a\)?|403\s*\(?b\)?|457\s*\(?b\)?|"
    r"roth\s*ira|traditional\s*ira|sep\s*ira|simple\s*ira|\bira\b|"
    r"defined\s*contribution|deferred\s*compensation|pension|retirement|rrsp)\b",
    re.IGNORECASE,
)

ASSET_CLASS_META: dict[str, tuple[str, str]] = {
    "RETIREMENT": ("Retirement (401k / IRA)", "#a855f7"),
    SecurityAssetClass.EQUITY.value: ("Equities", "#2563eb"),
    SecurityAssetClass.ETF.value: ("Equity ETFs", "#10b981"),
    "CASH_ETF": ("Cash & T-Bill ETFs", "#06b6d4"),
    "BOND_ETF": ("Bond & Fixed Income ETFs", "#38bdf8"),
    "COMMODITY_ETF": ("Gold & Commodity ETFs", "#eab308"),
    SecurityAssetClass.MUTUAL_FUND.value: ("Mutual Funds", "#6366f1"),
    SecurityAssetClass.CRYPTO.value: ("Crypto", "#f59e0b"),
    "CD": ("CDs & Term Deposits", "#14b8a6"),
    SecurityAssetClass.CASH.value: ("Cash & Money Market", "#22d3ee"),
    SecurityAssetClass.DERIVATIVE.value: ("Derivatives", "#ec4899"),
    "UNITEMIZED": ("Unitemized Brokerage", "#64748b"),
}

_CASH_ETF_TICKERS = frozenset(
    {
        "SGOV",
        "BIL",
        "BILS",
        "USFR",
        "SHV",
        "TFLO",
        "TBIL",
        "CLIP",
        "GBIL",
        "BOXX",
        "JPST",
        "MINT",
        "PULS",
        "ICSH",
        "NEAR",
        "GSY",
        "CLTL",
        "XHLF",
        "OBIL",
        "UBIL",
        "CASH",
        "PSA",
        "CBIL",
        "CSAV",
        "HISA",
        "ZMMK",
        "CMR",
    }
)
_CASH_ETF_NAME_RE = re.compile(
    r"\b(0-3\s*month|1-3\s*month|ultra[- ]?short|t-?bill|treasury\s*bill|"
    r"floating\s*rate\s*treasury|money\s*market|high\s*interest\s*savings)\b",
    re.IGNORECASE,
)

_BOND_ETF_TICKERS = frozenset(
    {
        "BND",
        "AGG",
        "BNDX",
        "TLT",
        "IEF",
        "IEI",
        "SHY",
        "VGSH",
        "VGIT",
        "VGLT",
        "SCHO",
        "SCHR",
        "SCHZ",
        "TIP",
        "VTIP",
        "STIP",
        "SCHP",
        "MUB",
        "VTEB",
        "SUB",
        "HYD",
        "LQD",
        "VCIT",
        "VCSH",
        "VCLT",
        "IGSB",
        "IGIB",
        "HYG",
        "JNK",
        "USHY",
        "GOVT",
        "SPTL",
        "SPTS",
        "BSV",
        "BIV",
        "BLV",
        "EMB",
        "VWOB",
        "XBB",
        "VAB",
        "ZAG",
    }
)
_BOND_ETF_NAME_RE = re.compile(
    r"\b(bond|treasury|tax-?exempt|municipal|muni\b|fixed\s*income|"
    r"corporate\s*debt|aggregate\s*bond|inflation[- ]protected|tips\b)\b",
    re.IGNORECASE,
)

_COMMODITY_ETF_TICKERS = frozenset(
    {
        "GLD",
        "GLDM",
        "IAU",
        "IAUM",
        "SGOL",
        "BAR",
        "PHYS",
        "SLV",
        "SIVR",
        "PSLV",
        "PPLT",
        "PALL",
        "USO",
        "UNG",
        "DBC",
        "PDBC",
        "GSG",
        "COMT",
        "BCI",
        "CPER",
        "DBA",
    }
)
_COMMODITY_ETF_NAME_RE = re.compile(
    r"\b(gold\s*(trust|shares|minishares|bullion)|silver\s*(trust|shares|bullion)|"
    r"physical\s*(gold|silver|platinum|palladium)|commodit(y|ies)|crude\s*oil\s*fund)\b",
    re.IGNORECASE,
)

_CRYPTO_ETF_TICKERS = frozenset(
    {
        "IBIT",
        "FBTC",
        "BITB",
        "ARKB",
        "GBTC",
        "HODL",
        "EZBC",
        "BRRR",
        "BTCO",
        "BITO",
        "ETHA",
        "FETH",
        "ETHE",
        "ETHW",
        "ETHV",
        "BTCC",
        "ETHX",
    }
)
_CRYPTO_ETF_NAME_RE = re.compile(
    r"\b(bitcoin|ethereum|ether\s*(trust|etf)|spot\s*crypto)\b",
    re.IGNORECASE,
)


def classify_effective_asset_class(sec: Security) -> str:
    """Sub-classify ETFs by economic exposure (Cash/T-Bill, Bond, Gold/Commodity, Crypto, Equity ETF)."""
    raw = (sec.asset_class or SecurityAssetClass.EQUITY.value).strip().upper()
    if raw != SecurityAssetClass.ETF.value:
        return raw

    ticker = (sec.ticker_symbol or "").strip().upper()
    # Strip exchange suffixes such as ".TO" for Canadian ETFs when checking base ticker
    base_ticker = ticker.split(".")[0] if ticker else ""
    name = (sec.name or "").strip()

    if base_ticker in _CASH_ETF_TICKERS or (name and _CASH_ETF_NAME_RE.search(name)):
        return "CASH_ETF"
    if base_ticker in _CRYPTO_ETF_TICKERS or (name and _CRYPTO_ETF_NAME_RE.search(name)):
        return SecurityAssetClass.CRYPTO.value
    if base_ticker in _COMMODITY_ETF_TICKERS or (name and _COMMODITY_ETF_NAME_RE.search(name)):
        return "COMMODITY_ETF"
    if base_ticker in _BOND_ETF_TICKERS or (name and _BOND_ETF_NAME_RE.search(name)):
        return "BOND_ETF"

    return SecurityAssetClass.ETF.value


def is_retirement_account(acc: Account) -> bool:
    """Return True when an investment account is a tax-advantaged retirement plan (401k, 403b, 457b, IRA, etc.)."""
    sub = (acc.subtype or "").strip().lower()
    if sub in _RETIREMENT_SUBTYPES:
        return True
    name = (acc.name or "").strip()
    if name and _RETIREMENT_NAME_RE.search(name):
        return True
    return False


def _fmt_money(value: Decimal) -> str:
    """Format Decimal to standard 2-decimal-place currency string."""
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if quantized == Decimal("-0.00"):
        quantized = _ZERO
    return f"{quantized:.2f}"


def _fmt_quantity(value: Decimal) -> str:
    """Format Decimal quantity cleanly without trailing zeroes or scientific notation."""
    quantized = value.quantize(_EIGHT_DP, rounding=ROUND_HALF_UP)
    if quantized == 0:
        return "0"
    text = format(quantized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _pct(numerator: Decimal, denominator: Decimal) -> float:
    if denominator == 0:
        return 0.0
    return round(float((numerator / denominator) * _HUNDRED), 2)


async def compute_investment_portfolio(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    as_of_date: date | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    """Compute household investment portfolio KPIs, asset allocation, account rollups, and holdings."""
    today = as_of_date or utcnow().date()
    active_currency, available_currencies = await resolve_investment_currency(
        db=db,
        household_id=household_id,
        requested_currency=currency,
    )

    # 1. Load all non-hidden holdings for this household joined with Security, Account, and Connection
    holdings_stmt = (
        select(Holding, Security, Account, InstitutionConnection.institution_name)
        .join(Security, Holding.security_id == Security.id)
        .join(Account, Holding.account_id == Account.id)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
        )
    )
    holding_rows = list((await db.execute(holdings_stmt)).all())

    # 2. Load all non-hidden INVESTMENT accounts, CD / term deposit accounts, and accounts with holdings
    accounts_with_holdings_ids = {acc.id for _, _, acc, _ in holding_rows}
    accounts_stmt = (
        select(Account, InstitutionConnection.institution_name)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
        )
    )
    all_currency_account_rows = list((await db.execute(accounts_stmt)).all())
    account_rows = [
        (acc, inst_name)
        for acc, inst_name in all_currency_account_rows
        if (
            acc.type == AccountType.INVESTMENT.value
            or acc.id in accounts_with_holdings_ids
            or is_cd_account(acc)
        )
    ]
    cd_account_ids = {acc.id for acc, _ in account_rows if is_cd_account(acc)}

    # Group holdings by account_id
    holdings_by_account: dict[
        uuid.UUID, list[tuple[Holding, Security, Account, str | None]]
    ] = defaultdict(list)
    for row in holding_rows:
        holdings_by_account[row[2].id].append(row)

    # 2b. Precompute trailing 12-month passive dividends & interest per account
    trailing_start = today - timedelta(days=365)
    div_stmt = (
        select(InvestmentTransaction.account_id, InvestmentTransaction.amount)
        .join(Account, InvestmentTransaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
            InvestmentTransaction.date >= trailing_start,
            InvestmentTransaction.date <= today,
            InvestmentTransaction.amount > 0,
            or_(
                func.lower(InvestmentTransaction.inv_subtype).in_(
                    _PASSIVE_INCOME_SUBTYPES
                ),
                (
                    (InvestmentTransaction.inv_type == InvestmentTxType.CASH.value)
                    & InvestmentTransaction.inv_subtype.is_(None)
                ),
            ),
        )
    )
    div_rows = list((await db.execute(div_stmt)).all())
    div_by_account: dict[uuid.UUID, Decimal] = defaultdict(lambda: _ZERO)
    trailing_12m_dividends = _ZERO
    for div_acc_id, div_amt in div_rows:
        div_by_account[div_acc_id] += div_amt
        trailing_12m_dividends += div_amt

    # Also include trailing 12-month bank-synced interest earned on CD / term deposit accounts
    if cd_account_ids:
        cd_int_stmt = select(Transaction.account_id, Transaction.amount).where(
            Transaction.account_id.in_(cd_account_ids),
            Transaction.deleted_at.is_(None),
            Transaction.is_excluded.is_(False),
            Transaction.cash_flow_type == CashFlowType.INCOME.value,
            Transaction.amount > 0,
            Transaction.posted_date >= trailing_start,
            Transaction.posted_date <= today,
        )
        for cd_acc_id, cd_amt in (await db.execute(cd_int_stmt)).all():
            div_by_account[cd_acc_id] += cd_amt
            trailing_12m_dividends += cd_amt

    # 3. Compute per-account summaries and total portfolio market value
    total_market_value = _ZERO
    holdings_total_mv = _ZERO
    mv_with_cost_basis = _ZERO
    total_cost_basis_sum = _ZERO
    holdings_with_cost_basis = 0
    holdings_missing_cost_basis = 0

    # Asset allocation buckets (portfolio-wide: retirement accounts live in dedicated RETIREMENT slice)
    asset_class_totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    asset_class_counts: dict[str, int] = defaultdict(int)

    by_account_raw: list[tuple[Decimal, dict[str, Any]]] = []
    for acc, inst_name in account_rows:
        acc_is_ret = is_retirement_account(acc)
        acc_is_cd = is_cd_account(acc)
        acc_holdings = holdings_by_account.get(acc.id, [])
        if acc_holdings:
            acc_mv = sum((h.market_value for h, _, _, _ in acc_holdings), _ZERO)
            acc_cb_items = [
                (h.market_value, h.cost_basis)
                for h, _, _, _ in acc_holdings
                if h.cost_basis is not None
            ]
            if acc_cb_items:
                acc_cb = sum((cb for _, cb in acc_cb_items), _ZERO)
                acc_mv_cb = sum((mv for mv, _ in acc_cb_items), _ZERO)
                acc_gain = acc_mv_cb - acc_cb
                acc_gain_pct: float | None = (
                    _pct(acc_gain, acc_cb) if acc_cb > 0 else 0.0
                )
            else:
                acc_cb = None
                acc_gain = None
                acc_gain_pct = None
        else:
            acc_mv = acc.current_balance
            acc_cb = None
            acc_gain = None
            acc_gain_pct = None
            # Include unitemized positive account balances (e.g. 401(k), CDs, or brokerages without granular holdings)
            # in Asset Allocation so the donut reconciles 100% with Total Portfolio Value.
            if acc_mv > 0:
                if acc_is_ret:
                    fallback_bucket = "RETIREMENT"
                elif acc_is_cd:
                    fallback_bucket = "CD"
                else:
                    fallback_bucket = "UNITEMIZED"
                asset_class_totals[fallback_bucket] += acc_mv
                asset_class_counts[fallback_bucket] += 1

        total_market_value += acc_mv
        by_account_raw.append(
            (
                acc_mv,
                {
                    "account_id": acc.id,
                    "account_name": acc.name,
                    "institution_name": inst_name,
                    "subtype": "cd" if acc_is_cd else acc.subtype,
                    "mask": acc.mask,
                    "is_retirement": acc_is_ret,
                    "market_value": _fmt_money(acc_mv),
                    "cost_basis": _fmt_money(acc_cb) if acc_cb is not None else None,
                    "unrealized_gain": (
                        _fmt_money(acc_gain) if acc_gain is not None else None
                    ),
                    "unrealized_gain_pct": acc_gain_pct,
                    "trailing_12m_dividends": _fmt_money(div_by_account[acc.id]),
                    "holding_count": len(acc_holdings),
                },
            )
        )

    by_account_raw.sort(key=lambda item: item[0], reverse=True)
    by_account = [item[1] for item in by_account_raw]

    # 4. Aggregate holdings & asset allocation
    for h, sec, acc, _ in holding_rows:
        holdings_total_mv += h.market_value
        eff_asset_class = classify_effective_asset_class(sec)
        alloc_bucket = "RETIREMENT" if is_retirement_account(acc) else eff_asset_class
        asset_class_totals[alloc_bucket] += h.market_value
        asset_class_counts[alloc_bucket] += 1

        if h.cost_basis is not None:
            holdings_with_cost_basis += 1
            mv_with_cost_basis += h.market_value
            total_cost_basis_sum += h.cost_basis
        else:
            holdings_missing_cost_basis += 1

    if holdings_with_cost_basis > 0:
        total_cost_basis: Decimal | None = total_cost_basis_sum
        total_unrealized_gain: Decimal | None = (
            mv_with_cost_basis - total_cost_basis_sum
        )
        total_unrealized_gain_pct: float | None = (
            _pct(total_unrealized_gain, total_cost_basis_sum)
            if total_cost_basis_sum > 0
            else 0.0
        )
    else:
        total_cost_basis = None
        total_unrealized_gain = None
        total_unrealized_gain_pct = None

    # Build by_asset_class sorted by market_value DESC
    alloc_denom = sum(asset_class_totals.values(), _ZERO)
    by_asset_class: list[dict[str, Any]] = []
    for asset_class, ac_mv in sorted(
        asset_class_totals.items(),
        key=lambda kv: kv[1],
        reverse=True,
    ):
        if ac_mv <= 0:
            continue
        label, color = ASSET_CLASS_META.get(
            asset_class, (asset_class.replace("_", " ").title(), "#64748b")
        )
        by_asset_class.append(
            {
                "asset_class": asset_class,
                "label": label,
                "market_value": _fmt_money(ac_mv),
                "weight_pct": _pct(ac_mv, alloc_denom) if alloc_denom > 0 else 0.0,
                "holding_count": asset_class_counts[asset_class],
                "color": color,
            }
        )

    # Absorb tiny +/- 0.01 rounding residual on the largest slice so weights sum cleanly to 100.00%
    if by_asset_class and alloc_denom > 0:
        w_sum = sum((Decimal(str(s["weight_pct"])) for s in by_asset_class), _ZERO)
        diff = _HUNDRED - w_sum
        if diff != _ZERO and abs(diff) <= Decimal("0.05"):
            by_asset_class[0]["weight_pct"] = float(
                (Decimal(str(by_asset_class[0]["weight_pct"])) + diff).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                )
            )

    # Build holdings list sorted by market_value DESC
    sorted_holdings = sorted(
        holding_rows,
        key=lambda row: row[0].market_value,
        reverse=True,
    )
    holdings_out: list[dict[str, Any]] = []
    holding_weight_denom = total_market_value if total_market_value > 0 else holdings_total_mv

    for h, sec, acc, inst_name in sorted_holdings:
        acc_is_ret = is_retirement_account(acc)
        eff_asset_class = classify_effective_asset_class(sec)
        if h.cost_basis is not None:
            h_gain: Decimal | None = h.market_value - h.cost_basis
            h_gain_pct: float | None = (
                _pct(h_gain, h.cost_basis) if h.cost_basis > 0 else 0.0
            )
        else:
            h_gain = None
            h_gain_pct = None

        holdings_out.append(
            {
                "id": h.id,
                "account_id": acc.id,
                "account_name": acc.name,
                "institution_name": inst_name,
                "is_retirement": acc_is_ret,
                "security_id": sec.id,
                "ticker_symbol": sec.ticker_symbol,
                "security_name": sec.name,
                "asset_class": eff_asset_class,
                "allocation_bucket": "RETIREMENT" if acc_is_ret else eff_asset_class,
                "quantity": _fmt_quantity(h.quantity),
                "institution_price": _fmt_money(h.institution_price),
                "market_value": _fmt_money(h.market_value),
                "cost_basis": (
                    _fmt_money(h.cost_basis) if h.cost_basis is not None else None
                ),
                "unrealized_gain": _fmt_money(h_gain) if h_gain is not None else None,
                "unrealized_gain_pct": h_gain_pct,
                "weight_pct": (
                    _pct(h.market_value, holding_weight_denom)
                    if holding_weight_denom > 0
                    else 0.0
                ),
                "currency": sec.currency or acc.currency or "USD",
            }
        )

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "total_market_value": _fmt_money(total_market_value),
        "total_cost_basis": (
            _fmt_money(total_cost_basis) if total_cost_basis is not None else None
        ),
        "total_unrealized_gain": (
            _fmt_money(total_unrealized_gain)
            if total_unrealized_gain is not None
            else None
        ),
        "total_unrealized_gain_pct": total_unrealized_gain_pct,
        "holdings_missing_cost_basis": holdings_missing_cost_basis,
        "trailing_12m_dividends": _fmt_money(trailing_12m_dividends),
        "by_asset_class": by_asset_class,
        "by_account": by_account,
        "holdings": holdings_out,
    }


async def list_investment_transactions(
    db: AsyncSession,
    household_id: uuid.UUID,
    account_id: uuid.UUID | None = None,
    inv_type: str | None = None,
    asset_class: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    search: str | None = None,
    currency: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """List paginated, filtered brokerage investment transactions scoped to a household."""
    safe_page = max(1, page)
    safe_page_size = max(1, min(page_size, 200))

    filters: list[Any] = [Account.household_id == household_id]
    if account_id is not None:
        filters.append(InvestmentTransaction.account_id == account_id)
    if inv_type is not None and inv_type.strip():
        filters.append(InvestmentTransaction.inv_type == inv_type.strip().upper())
    if start_date is not None:
        filters.append(InvestmentTransaction.date >= start_date)
    if end_date is not None:
        filters.append(InvestmentTransaction.date <= end_date)
    norm_currency = normalize_currency(currency)
    if norm_currency is not None:
        filters.append(func.upper(Account.currency) == norm_currency)
    if search is not None and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            or_(
                InvestmentTransaction.name.ilike(pattern),
                InvestmentTransaction.inv_subtype.ilike(pattern),
                Security.ticker_symbol.ilike(pattern),
                Security.name.ilike(pattern),
            )
        )

    # Resolve retirement/unitemized account sets when asset_class filter is requested
    norm_asset_class = asset_class.strip().upper() if asset_class and asset_class.strip() else None
    if norm_asset_class is not None:
        hh_accs = list(
            (
                await db.execute(
                    select(Account).where(Account.household_id == household_id)
                )
            )
            .scalars()
            .all()
        )
        retirement_acc_ids = [a.id for a in hh_accs if is_retirement_account(a)]
        non_retirement_acc_ids = [a.id for a in hh_accs if not is_retirement_account(a)]

        if norm_asset_class == "RETIREMENT":
            if retirement_acc_ids:
                filters.append(InvestmentTransaction.account_id.in_(retirement_acc_ids))
            else:
                return {"items": [], "total": 0, "page": safe_page, "page_size": safe_page_size}
        elif norm_asset_class == "CD":
            cd_ids = [a.id for a in hh_accs if is_cd_account(a)]
            if cd_ids:
                filters.append(InvestmentTransaction.account_id.in_(cd_ids))
            else:
                return {"items": [], "total": 0, "page": safe_page, "page_size": safe_page_size}
        elif norm_asset_class == "UNITEMIZED":
            # Non-retirement, non-CD accounts that have 0 holdings rows
            held_acc_ids = set(
                (
                    await db.execute(
                        select(Holding.account_id)
                        .join(Account, Holding.account_id == Account.id)
                        .where(Account.household_id == household_id)
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            cd_id_set = {a.id for a in hh_accs if is_cd_account(a)}
            unitemized_ids = [
                aid
                for aid in non_retirement_acc_ids
                if aid not in held_acc_ids and aid not in cd_id_set
            ]
            if unitemized_ids:
                filters.append(InvestmentTransaction.account_id.in_(unitemized_ids))
            else:
                return {"items": [], "total": 0, "page": safe_page, "page_size": safe_page_size}
        else:
            # Specific security asset class (including ETF sub-classifications: CASH_ETF, BOND_ETF, COMMODITY_ETF, ETF, CRYPTO, etc.)
            if account_id is None and retirement_acc_ids:
                # In portfolio-wide mode, retirement accounts belong to the RETIREMENT slice
                filters.append(InvestmentTransaction.account_id.notin_(retirement_acc_ids))

            all_secs = list((await db.execute(select(Security))).scalars().all())
            matching_sec_ids = [
                s.id
                for s in all_secs
                if classify_effective_asset_class(s) == norm_asset_class
            ]
            if norm_asset_class == SecurityAssetClass.CASH.value:
                if matching_sec_ids:
                    filters.append(
                        or_(
                            InvestmentTransaction.security_id.in_(matching_sec_ids),
                            (
                                (InvestmentTransaction.inv_type == InvestmentTxType.CASH.value)
                                & InvestmentTransaction.security_id.is_(None)
                            ),
                        )
                    )
                else:
                    filters.append(
                        (InvestmentTransaction.inv_type == InvestmentTxType.CASH.value)
                        & InvestmentTransaction.security_id.is_(None)
                    )
            else:
                if matching_sec_ids:
                    filters.append(InvestmentTransaction.security_id.in_(matching_sec_ids))
                else:
                    return {
                        "items": [],
                        "total": 0,
                        "page": safe_page,
                        "page_size": safe_page_size,
                    }

    count_stmt = (
        select(func.count(InvestmentTransaction.id))
        .select_from(InvestmentTransaction)
        .join(Account, InvestmentTransaction.account_id == Account.id)
        .outerjoin(Security, InvestmentTransaction.security_id == Security.id)
        .where(*filters)
    )
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    data_stmt = (
        select(
            InvestmentTransaction,
            Account,
            InstitutionConnection.institution_name,
            Security,
        )
        .join(Account, InvestmentTransaction.account_id == Account.id)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .outerjoin(Security, InvestmentTransaction.security_id == Security.id)
        .where(*filters)
        .order_by(InvestmentTransaction.date.desc(), InvestmentTransaction.id.desc())
        .offset((safe_page - 1) * safe_page_size)
        .limit(safe_page_size)
    )
    rows = list((await db.execute(data_stmt)).all())

    items: list[dict[str, Any]] = []
    for tx, acc, institution_name, sec in rows:
        items.append(
            {
                "id": tx.id,
                "account_id": tx.account_id,
                "account_name": acc.name,
                "institution_name": institution_name,
                "is_retirement": is_retirement_account(acc),
                "security_id": tx.security_id,
                "ticker_symbol": sec.ticker_symbol if sec else None,
                "security_name": sec.name if sec else None,
                "asset_class": classify_effective_asset_class(sec) if sec else None,
                "date": tx.date,
                "name": tx.name,
                "inv_type": tx.inv_type,
                "inv_subtype": tx.inv_subtype,
                "quantity": (
                    _fmt_quantity(tx.quantity) if tx.quantity is not None else None
                ),
                "price": _fmt_money(tx.price) if tx.price is not None else None,
                "fees": _fmt_money(tx.fees) if tx.fees is not None else None,
                "amount": _fmt_money(tx.amount),
                "currency": tx.currency,
            }
        )

    return {
        "items": items,
        "total": total,
        "page": safe_page,
        "page_size": safe_page_size,
    }
