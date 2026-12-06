"""Guided CSV bank statement importer with presets, sign normalization, and idempotent commits.

Supports real-world CSV exports from Apple Card, Chase, American Express, Citi,
Bank of America, Fidelity, Vanguard, and generic auto-detected bank statements.

Domain guarantees:
- Strict household_id tenant isolation on all database operations.
- Exact Decimal arithmetic (+inflow, -outflow canonical sign convention).
- Deterministic per-row idempotency key using occurrence_index so identical same-day
  purchases are both imported while re-uploading the same CSV cleanly skips duplicates.
- Atomic commit followed by automatic internal transfer pairing and Tier-1 categorization.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.categorizer import categorize_household_transactions
from app.domain.currency import normalize_currency
from app.domain.transfer_pairing import pair_internal_transfers
from app.models.account import Account, AccountBalanceSnapshot
from app.models.enums import AccountType, CashFlowType, SecurityAssetClass
from app.models.investment import Holding, HoldingSnapshot, Security
from app.models.transaction import Transaction

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")

_WHITESPACE_RE = re.compile(r"\s+")

# ---------------------------------------------------------------------------
# Bank CSV Export Presets & Walkthrough Metadata
# ---------------------------------------------------------------------------

BANK_CSV_PRESETS: dict[str, dict[str, Any]] = {
    "apple_card": {
        "id": "apple_card",
        "name": "Apple Card (Goldman Sachs)",
        "account_type": AccountType.CREDIT.value,
        "default_subtype": "credit card",
        "default_invert_signs": True,
        "sample_headers": [
            "Transaction Date",
            "Clearing Date",
            "Description",
            "Merchant",
            "Category",
            "Type",
            "Amount (USD)",
        ],
        "export_steps": [
            "iPhone / iPad: Open the Wallet app and tap your Apple Card.",
            "Tap Card Balance, scroll down to Statements, and select the monthly statement you want to export.",
            "Tap Export Transactions, choose Comma Separated Values (CSV), and save to Files or AirDrop to your computer.",
            "Web alternative: Sign in at card.apple.com with your Apple Account, click Statements in the left sidebar, pick a month, and click Download CSV.",
            "Upload the .csv file here — Coffer automatically flips Apple Card's positive purchase signs and tags Payment rows as Credit Card Payments.",
        ],
        "notes": (
            "Apple Card exports purchases as positive numbers and payments/refunds as negative numbers. "
            "Sign inversion is enabled automatically, and rows with Type = 'Payment' are classified as "
            "Credit Card Payment (TRANSFER) so they pair with your checking account payment without double-counting."
        ),
        "aliases": [
            "apple",
            "apple card",
            "applecard",
            "goldman",
            "goldman sachs",
            "gsbank",
            "applecard gsbank",
        ],
    },
    "chase": {
        "id": "chase",
        "name": "Chase (Checking / Credit Card)",
        "account_type": AccountType.CREDIT.value,
        "default_subtype": "credit card",
        "default_invert_signs": False,
        "sample_headers": [
            "Transaction Date",
            "Post Date",
            "Description",
            "Category",
            "Type",
            "Amount",
        ],
        "export_steps": [
            "Sign in at chase.com and click your Checking, Savings, or Credit Card account.",
            "Click the Download account activity icon (downward arrow into a tray) above the transactions table.",
            "Confirm your Account, set File type to Spreadsheet (Excel, CSV), and choose your Activity date range (Chase typically allows up to 24 months of activity per export).",
            "Click Download to save the .csv file, then upload it here.",
        ],
        "notes": (
            "Supports both Chase Credit Card CSVs (Transaction Date, Post Date, Description, Category, Type, Amount) "
            "and Chase Checking CSVs (Posting Date, Description, Amount, Type, Balance). Chase already uses "
            "negative numbers for outflows and positive numbers for inflows."
        ),
        "aliases": [
            "chase",
            "jpmorgan",
            "jp morgan",
            "chase bank",
            "sapphire",
            "chase freedom",
        ],
    },
    "amex": {
        "id": "amex",
        "name": "American Express",
        "account_type": AccountType.CREDIT.value,
        "default_subtype": "credit card",
        "default_invert_signs": True,
        "sample_headers": ["Date", "Description", "Amount"],
        "export_steps": [
            "Sign in at americanexpress.com and select your card account.",
            "Click Statements & Activity in the top navigation bar.",
            "Select your date range or statement period, then click the Download icon on the right side of the transactions table.",
            "Choose CSV as the file format (you can include or omit additional transaction details) and click Download.",
            "Upload the .csv file here — Amex positive charge amounts are automatically converted to outflows.",
        ],
        "notes": (
            "American Express exports card purchases as positive amounts and payments/credits as negative amounts. "
            "Sign inversion is enabled automatically."
        ),
        "aliases": ["amex", "american express", "americanexpress"],
    },
    "citi": {
        "id": "citi",
        "name": "Citi Credit Card",
        "account_type": AccountType.CREDIT.value,
        "default_subtype": "credit card",
        "default_invert_signs": False,
        "sample_headers": ["Status", "Date", "Description", "Debit", "Credit"],
        "export_steps": [
            "Sign in at online.citi.com and open your Citi Checking, Savings, or Credit Card account.",
            "Under the Transactions section, choose a statement period or Custom Date Range and click View.",
            "Click Download Transactions (or the Download icon) and choose CSV / Comma-Delimited (.csv) format.",
            "Upload the .csv file here — split Debit and Credit columns (or single Amount columns) are automatically normalized. Note: some Citi credit card portals restrict direct CSV downloads to checking/savings; use Plaid Link for live Citi card sync when available.",
        ],
        "notes": (
            "Supports Citi CSV exports with split Debit/Credit columns (Status, Date, Description, Debit, Credit "
            "or Date, Description, Debit, Credit) as well as single Amount columns. Debit values are normalized "
            "to negative outflows and Credit values to positive inflows."
        ),
        "aliases": ["citi", "citibank", "citi card", "citicard", "citi credit"],
    },
    "bofa": {
        "id": "bofa",
        "name": "Bank of America",
        "account_type": AccountType.DEPOSITORY.value,
        "default_subtype": "checking",
        "default_invert_signs": False,
        "sample_headers": ["Date", "Description", "Amount", "Running Bal."],
        "export_steps": [
            "Sign in at bankofamerica.com and select your Checking, Savings, or Credit Card account.",
            "In the Activity tab, click Download above the transaction list.",
            "Choose your date range or statement period and select Microsoft Excel Format (CSV) / Comma-Separated Values.",
            "Click Download Transactions to save stmt.csv, then upload it here.",
        ],
        "notes": (
            "Supports both Bank of America Checking/Savings CSVs (with leading summary block + Date, Description, "
            "Amount, Running Bal.) and Bank of America Credit Card CSVs (Posted Date, Reference Number, Payee, "
            "Address, Amount). Leading summary and 'Beginning balance' rows are skipped automatically."
        ),
        "aliases": [
            "bofa",
            "boa",
            "bank of america",
            "bankofamerica",
            "b of a",
        ],
    },
    "fidelity": {
        "id": "fidelity",
        "name": "Fidelity (Brokerage / Cash Management / Credit Card)",
        "account_type": AccountType.INVESTMENT.value,
        "default_subtype": "brokerage",
        "default_invert_signs": False,
        "sample_headers": [
            "Run Date",
            "Action",
            "Symbol",
            "Description",
            "Amount ($)",
        ],
        "export_steps": [
            "Sign in at fidelity.com (or NetBenefits for workplace 401(k) plans) and select your account.",
            "For Transactions: open Activity & Orders -> History, set a date range (Fidelity caps custom ranges at ~90 days per download — upload multiple chunks safely; duplicates are auto-skipped), wait for rows to finish loading, and click the Download (CSV) icon.",
            "For Holdings / Balances: open Portfolio -> Positions and click the Download (CSV) icon to import current positions and cost basis directly into /investments.",
            "For Fidelity Rewards Visa credit card: open the card -> Transactions -> Download -> CSV (Date, Transaction, Name, Memo, Amount).",
        ],
        "notes": (
            "Supports Fidelity Brokerage / CMA History CSVs (Run Date, Action, Symbol, Description / Security Description, "
            "Amount ($)), Fidelity Positions CSVs (Symbol, Description, Quantity, Last Price, Current Value, Cost Basis Total), "
            "and Fidelity Credit Card CSVs (Date, Transaction, Name, Memo, Amount). Preamble and footer disclaimers are ignored."
        ),
        "aliases": [
            "fidelity",
            "fidelity investments",
            "fidelity brokerage",
            "fidelity cma",
            "fidelity cash management",
            "fidelity credit card",
            "elan",
        ],
    },
    "vanguard": {
        "id": "vanguard",
        "name": "Vanguard",
        "account_type": AccountType.INVESTMENT.value,
        "default_subtype": "brokerage",
        "default_invert_signs": False,
        "sample_headers": [
            "Trade Date",
            "Settlement Date",
            "Transaction Type",
            "Transaction Description",
            "Investment Name",
            "Symbol",
            "Net Amount",
        ],
        "export_steps": [
            "Retail Brokerage / IRA: Sign in at vanguard.com -> My Accounts -> Transaction History (or Balances & Holdings -> Download Center).",
            "Workplace 401(k): Sign in at workplace.vanguard.com (or retirementplans.vanguard.com), open your 401(k) plan -> Holdings or Transaction History -> Download Center.",
            "Choose 'A spreadsheet-compatible CSV file' (avoid OFX/QFX), pick your date range (up to 18 months) and account(s), and click Download to save OfxDownload.csv.",
            "Upload OfxDownload.csv here — Coffer parses BOTH the top Holdings/Positions table (including 401(k) Plan Name/Fund Name/Shares/Total Value) AND the Transactions table, automatically updating your /investments portfolio and balance.",
        ],
        "notes": (
            "Supports both Vanguard Retail (Account Number, Investment Name, Symbol, Shares, Share Price, Total Value + "
            "Trade Date / Net Amount transactions) and Vanguard Workplace 401(k) OfxDownload.csv (Plan Number, Plan Name, "
            "Fund Name, Shares, Price, Total Value + Trade Date / Dollar Amount transactions), including unquoted commas "
            "in employer plan names and holdings-only exports."
        ),
        "aliases": ["vanguard", "vanguard brokerage", "vanguard ira", "vanguard 401k"],
    },
    "td_canada": {
        "id": "td_canada",
        "name": "TD Canada Trust (EasyWeb)",
        "account_type": AccountType.DEPOSITORY.value,
        "default_subtype": "checking",
        "default_invert_signs": False,
        "sample_headers": ["Date", "Description", "Withdrawals", "Deposits", "Balance"],
        "export_steps": [
            "Sign in at easyweb.td.com in a desktop browser (the TD mobile app restricts CSV downloads) and click your Chequing or Savings account.",
            "Under Account Activity, select your timeframe or Custom Date Range (up to 18 months).",
            "Scroll to the bottom of the transactions table to the Download section, choose Spreadsheet (.CSV), and click Download to save accountactivity.csv.",
            "Upload the .csv file here and select your existing TD account — Coffer handles both headerless and headered TD CSVs and automatically deduplicates any overlapping 90-day Plaid transactions.",
        ],
        "notes": (
            "TD EasyWeb exports 4- or 5-column CSVs (Date, Description, Withdrawals, Deposits[, Balance]) without a header row "
            "for Chequing/Savings accounts (TD credit cards usually require PDF or Plaid Link). Coffer auto-detects "
            "both headerless and headered TD exports and skips overlapping Plaid rows cleanly."
        ),
        "aliases": ["td", "td canada", "td canada trust", "td bank", "easyweb"],
    },
    "generic": {
        "id": "generic",
        "name": "Generic Bank CSV (Auto-Detect)",
        "account_type": AccountType.DEPOSITORY.value,
        "default_subtype": "checking",
        "default_invert_signs": False,
        "sample_headers": ["Date", "Description", "Amount"],
        "export_steps": [
            "Sign in to your bank or card issuer's online portal and navigate to Account Activity or Statements.",
            "Look for an Export or Download button and choose CSV (Comma-Separated Values).",
            "Upload the .csv file here — Coffer auto-detects Date, Description/Merchant, and Amount (or split Debit/Credit) columns.",
            "Check the preview table; if purchases show as positive inflows, toggle 'Invert Signs' before importing.",
        ],
        "notes": (
            "Works with most U.S. banks, credit unions, and card issuers. Automatically detects common "
            "Date, Description/Merchant/Payee, and single Amount or split Debit/Credit column headers."
        ),
        "aliases": ["generic", "other", "custom", "auto", "csv"],
    },
}

# CSV category hints -> Plaid PFCv2 detailed codes (used as Tier-1 fallback after MERCHANT_RULES)
_CSV_CATEGORY_TO_PFC: dict[str, tuple[str, str]] = {
    "payment": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
    "credit card payment": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
    "groceries": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "grocery": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "supermarkets": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "food & drink": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "food and drink": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "restaurants": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "restaurant": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "dining": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "gas": ("TRANSPORTATION", "TRANSPORTATION_GAS"),
    "gas & automotive": ("TRANSPORTATION", "TRANSPORTATION_GAS"),
    "transportation": ("TRANSPORTATION", "TRANSPORTATION_OTHER_TRANSPORTATION"),
    "travel": ("TRAVEL", "TRAVEL_OTHER_TRAVEL"),
    "airlines": ("TRAVEL", "TRAVEL_FLIGHTS"),
    "lodging": ("TRAVEL", "TRAVEL_LODGING"),
    "shopping": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
    "merchandise": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
    "entertainment": ("ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"),
    "health": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "health & wellness": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "medical": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "utilities": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_OTHER_UTILITIES"),
    "bills & utilities": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_OTHER_UTILITIES"),
    "insurance": ("GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"),
    "education": ("GENERAL_SERVICES", "GENERAL_SERVICES_EDUCATION"),
    "personal": ("PERSONAL_CARE", "PERSONAL_CARE_OTHER_PERSONAL_CARE"),
    "personal care": ("PERSONAL_CARE", "PERSONAL_CARE_OTHER_PERSONAL_CARE"),
    "home": ("HOME_IMPROVEMENT", "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT"),
    "fees & adjustments": ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES"),
}

_DATE_FORMATS: tuple[str, ...] = (
    "%m/%d/%Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m-%d-%Y",
    "%m/%d/%y",
    "%d-%b-%Y",
    "%b %d, %Y",
)

_GENERIC_DATE_HEADERS = (
    "posting date",
    "post date",
    "clearing date",
    "transaction date",
    "run date",
    "settlement date",
    "trade date",
    "date",
)
_GENERIC_AUTH_DATE_HEADERS = ("transaction date", "trade date", "authorized date")
_GENERIC_DESC_HEADERS = (
    "description",
    "transaction description",
    "name",
    "merchant",
    "payee",
    "memo",
    "action",
    "details",
)
_GENERIC_MERCHANT_HEADERS = ("merchant", "name", "payee", "investment name")
_GENERIC_AMOUNT_HEADERS = (
    "amount (usd)",
    "amount (cad)",
    "amount (eur)",
    "amount (gbp)",
    "amount ($)",
    "net amount",
    "dollar amount",
    "amount",
    "transaction amount",
    "principal amount",
)
_GENERIC_DEBIT_HEADERS = ("debit", "debits", "withdrawal", "withdrawals", "outflow", "charge")
_GENERIC_CREDIT_HEADERS = ("credit", "credits", "deposit", "deposits", "inflow")
_GENERIC_TYPE_HEADERS = (
    "type",
    "transaction type",
    "transaction activity",
    "transaction",
    "action",
    "details",
)
_GENERIC_CATEGORY_HEADERS = ("category", "bank category")


@dataclass(slots=True)
class ParsedCsvHolding:
    """Single normalized investment position extracted from a brokerage/401(k) CSV."""

    account_number: str | None
    plan_name: str | None
    security_name: str
    ticker_symbol: str | None
    shares: Decimal
    price: Decimal
    total_value: Decimal
    cost_basis: Decimal | None
    asset_class: str


@dataclass(slots=True)
class ParsedCsvRow:
    """Single normalized transaction row extracted from a CSV statement."""

    posted_date: date
    authorized_date: date | None
    merchant_name: str | None
    raw_description: str
    amount: Decimal
    category_hint: str | None
    type_hint: str | None
    plaid_pfc_primary: str | None
    plaid_pfc_detailed: str | None
    row_hash: str
    occurrence_index: int
    raw_row: dict[str, str]


@dataclass(slots=True)
class ParsedCsvResult:
    """Full parsed result of a CSV statement used by both preview and commit."""

    detected_preset: str
    preset_name: str
    invert_signs_applied: bool
    column_mapping: dict[str, str | None]
    rows: list[ParsedCsvRow]
    skipped_rows: int
    warnings: list[str]
    total_inflows: Decimal
    total_outflows: Decimal
    min_date: date | None
    max_date: date | None
    holdings: list[ParsedCsvHolding]
    total_holdings_value: Decimal
    suggested_account_name: str | None
    suggested_account_subtype: str | None


def list_csv_presets() -> list[dict[str, Any]]:
    """Return all bank CSV presets serialized for GET /api/v1/imports/presets."""
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "account_type": p["account_type"],
            "export_steps": list(p["export_steps"]),
            "notes": p["notes"],
            "sample_headers": list(p["sample_headers"]),
            "default_invert_signs": bool(p["default_invert_signs"]),
        }
        for p in BANK_CSV_PRESETS.values()
    ]


def resolve_csv_preset_by_name(institution_name: str) -> dict[str, Any]:
    """Fuzzy-match an institution name string to a BANK_CSV_PRESETS entry (fallback: generic)."""
    needle = _WHITESPACE_RE.sub(" ", (institution_name or "").strip().lower())
    if not needle:
        return BANK_CSV_PRESETS["generic"]

    if needle in BANK_CSV_PRESETS:
        return BANK_CSV_PRESETS[needle]

    # Exact alias match first
    for preset in BANK_CSV_PRESETS.values():
        if needle in preset.get("aliases", []):
            return preset

    # Substring match against aliases and preset name (longest alias match wins)
    best_preset: dict[str, Any] | None = None
    best_len = 0
    for preset_id, preset in BANK_CSV_PRESETS.items():
        if preset_id == "generic":
            continue
        candidates = [preset["name"].lower(), preset_id.replace("_", " "), *preset.get("aliases", [])]
        for alias in candidates:
            if alias and (alias in needle or needle in alias):
                if len(alias) > best_len:
                    best_len = len(alias)
                    best_preset = preset

    return best_preset or BANK_CSV_PRESETS["generic"]


def _fmt_money(value: Decimal) -> str:
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if quantized == Decimal("-0.00"):
        quantized = _ZERO
    return f"{quantized:.2f}"


def _norm_header(cell: str) -> str:
    cleaned = cell.replace("\ufeff", "").strip().lower()
    return _WHITESPACE_RE.sub(" ", cleaned)


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    # Handle ISO datetime strings like 2026-03-15T12:00:00Z
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_amount(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text or text in {"-", "--", "N/A", "n/a", "null", "None"}:
        return None

    negative = False
    # Accounting parentheses: (45.00) or ($45.00)
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    # Unicode minus signs
    text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\xa0", "")

    # Trailing minus sign: 45.00-
    if text.endswith("-"):
        negative = not negative
        text = text[:-1].strip()

    # Strip currency symbols, ISO prefixes, commas, spaces, leading +
    text = re.sub(
        r"(?i)\b(?:USD|CAD|EUR|GBP|JPY|CHF|AUD|NZD|HKD|SGD|CNY|MXN)\b",
        "",
        text,
    )
    text = re.sub(r"(?i)(?:US|CA|AU|NZ|HK|SG|C)\$", "", text)
    text = (
        text.replace("$", "")
        .replace("€", "")
        .replace("£", "")
        .replace("¥", "")
        .replace(",", "")
        .replace(" ", "")
    )
    if text.startswith("+"):
        text = text[1:]
    if text.startswith("-"):
        negative = not negative
        text = text[1:]

    if not text:
        return None

    try:
        val = Decimal(text)
    except InvalidOperation:
        return None

    if not val.is_finite():
        return None

    return -val if negative else val


def build_csv_external_tx_id(account_id: uuid.UUID, row_hash: str) -> str:
    """Construct the canonical deterministic external_tx_id for an imported CSV row."""
    return f"csv:{account_id}:{row_hash}"


def _build_row_hash(
    posted_date: date,
    amount: Decimal,
    raw_description: str,
    occurrence_index: int,
) -> str:
    """Compute the 32-char SHA-256 fingerprint for a normalized CSV transaction row."""
    canonical_amount = _fmt_money(amount)
    payload = (
        f"{posted_date.isoformat()}|{canonical_amount}|"
        f"{raw_description.strip().lower()}|{occurrence_index}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _pick_col(
    header_map: dict[str, int],
    candidates: tuple[str, ...],
) -> int | None:
    for name in candidates:
        if name in header_map:
            return header_map[name]
    return None


_KNOWN_CASH_TICKERS = {"VMFXX", "SPAXX", "FDRXX", "FZFXX", "SWVXX", "SPRXX", "VUSXX", "MMDA"}
_KNOWN_ETF_TICKERS = {
    "VOO", "VTI", "VXUS", "BND", "BNDX", "VT", "VUG", "VTV", "VGT", "VO", "VB",
    "SPY", "IVV", "QQQ", "QQQM", "SCHD", "SCHB", "SCHX", "SGOV", "BIL", "SHV",
    "AGG", "TLT", "GLD", "IAU", "XEQT", "VEQT", "VFV", "ZSP", "XIU", "VCN",
}


def _infer_holding_asset_class(security_name: str, ticker_symbol: str | None) -> str:
    """Infer SecurityAssetClass from fund/security name and optional ticker."""
    ticker = (ticker_symbol or "").strip().upper()
    name_l = (security_name or "").strip().lower()

    if ticker in _KNOWN_CASH_TICKERS or any(
        kw in name_l for kw in ("money market", "settlement fund", "cash sweep", "treasury money")
    ):
        return SecurityAssetClass.CASH.value

    if ticker in _KNOWN_ETF_TICKERS or " etf" in name_l or name_l.endswith("etf"):
        return SecurityAssetClass.ETF.value

    if (
        any(
            kw in name_l
            for kw in (
                "target retirement",
                "target date",
                "index fund",
                "mutual fund",
                "admiral",
                "institutional",
                "trust",
                "500 index",
                "total stock",
                "total bond",
                "freedom ",
            )
        )
        or (len(ticker) == 5 and ticker.isalpha() and ticker.endswith("X"))
    ):
        return SecurityAssetClass.MUTUAL_FUND.value

    return SecurityAssetClass.EQUITY.value


def _infer_retirement_subtype(plan_or_account_name: str | None) -> str | None:
    """Infer investment account subtype (e.g. '401k', 'ira') from a CSV plan/account name."""
    low = (plan_or_account_name or "").strip().lower()
    if not low:
        return None
    if any(k in low for k in ("401k", "401(k)", "403b", "403(b)", "457b", "retirement plan")):
        return "401k"
    if "roth ira" in low:
        return "roth"
    if "ira" in low or "rrsp" in low:
        return "ira"
    if "tfsa" in low:
        return "tfsa"
    if "hsa" in low:
        return "hsa"
    return None


def _trim_trailing_empty(cells: list[str]) -> list[str]:
    """Strip trailing empty cells caused by trailing commas in bank CSV exports."""
    end = len(cells)
    while end > 0 and not cells[end - 1].strip():
        end -= 1
    return [c.strip() for c in cells[:end]]


def _extract_holdings_from_rows(
    all_rows: list[list[str]],
) -> tuple[list[ParsedCsvHolding], str | None, str | None, str | None]:
    """Extract investment holdings from Vanguard 401(k), Vanguard Retail, or Fidelity Positions CSV sections.

    Returns (holdings, detected_holdings_preset, suggested_account_name, suggested_account_subtype).
    """
    holdings: list[ParsedCsvHolding] = []
    detected_preset: str | None = None
    suggested_name: str | None = None
    suggested_subtype: str | None = None

    scan_limit = min(len(all_rows), 50)
    idx = 0
    while idx < scan_limit:
        raw_hdr = _trim_trailing_empty([c.replace("\ufeff", "") for c in all_rows[idx]])
        norm_hdr = [_norm_header(c) for c in raw_hdr]
        hset = set(h for h in norm_hdr if h)

        # Format A: Vanguard Workplace / Institutional 401(k) Holdings
        # Plan Number,Plan Name,Fund Name,Shares,Price,Total Value[,]
        if {"fund name", "shares", "price", "total value"}.issubset(hset):
            detected_preset = "vanguard"
            has_plan_num = "plan number" in hset
            has_plan_name = "plan name" in hset
            j = idx + 1
            while j < len(all_rows):
                cells = _trim_trailing_empty(all_rows[j])
                if not cells:
                    break
                # Stop if we hit a subsequent transaction header
                row_norm = {_norm_header(c) for c in cells}
                if "trade date" in row_norm or "settlement date" in row_norm:
                    break
                # Anchor from the right to survive unquoted commas inside Plan Name
                # e.g. 12345,ACME, INC. 401K RETIREMENT PLAN,Target Retirement 2065,500.500,40.00000000,20020.00
                if len(cells) < 4:
                    j += 1
                    continue
                total_val = _parse_amount(cells[-1])
                price_val = _parse_amount(cells[-2])
                shares_val = _parse_amount(cells[-3])
                fund_name = cells[-4].strip()
                if total_val is None or shares_val is None or not fund_name:
                    j += 1
                    continue
                if price_val is None:
                    price_val = (
                        (total_val / shares_val) if shares_val != _ZERO else _ZERO
                    )
                prefix = cells[:-4]
                plan_num: str | None = None
                plan_name: str | None = None
                if has_plan_num and has_plan_name and len(prefix) >= 2:
                    plan_num = prefix[0].strip() or None
                    plan_name = ", ".join(p.strip() for p in prefix[1:] if p.strip()) or None
                elif has_plan_name and len(prefix) >= 1:
                    plan_name = ", ".join(p.strip() for p in prefix if p.strip()) or None
                elif has_plan_num and len(prefix) >= 1:
                    plan_num = prefix[0].strip() or None

                if plan_name and not suggested_name:
                    suggested_name = plan_name
                    suggested_subtype = _infer_retirement_subtype(plan_name)

                holdings.append(
                    ParsedCsvHolding(
                        account_number=plan_num,
                        plan_name=plan_name,
                        security_name=fund_name[:255],
                        ticker_symbol=None,
                        shares=shares_val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
                        price=price_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        total_value=total_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        cost_basis=None,
                        asset_class=_infer_holding_asset_class(fund_name, None),
                    )
                )
                j += 1
            break

        # Format B: Vanguard Retail Brokerage / IRA Holdings
        # Account Number,Investment Name,Symbol,Shares,Share Price,Total Value[,]
        if (
            {"investment name", "shares", "total value"}.issubset(hset)
            and ("share price" in hset or "price" in hset)
            and "trade date" not in hset
        ):
            detected_preset = "vanguard"
            has_symbol = "symbol" in hset
            has_acc_num = "account number" in hset
            j = idx + 1
            while j < len(all_rows):
                cells = _trim_trailing_empty(all_rows[j])
                if not cells:
                    break
                row_norm = {_norm_header(c) for c in cells}
                if "trade date" in row_norm or "settlement date" in row_norm:
                    break
                min_cols = 5 if has_symbol else 4
                if len(cells) < min_cols:
                    j += 1
                    continue
                total_val = _parse_amount(cells[-1])
                price_val = _parse_amount(cells[-2])
                shares_val = _parse_amount(cells[-3])
                if total_val is None or shares_val is None:
                    j += 1
                    continue
                if price_val is None:
                    price_val = (total_val / shares_val) if shares_val != _ZERO else _ZERO
                if has_symbol:
                    symbol_raw = cells[-4].strip().upper() or None
                    prefix = cells[:-4]
                else:
                    symbol_raw = None
                    prefix = cells[:-3]
                if has_acc_num and len(prefix) >= 2:
                    acc_num = prefix[0].strip() or None
                    inv_name = ", ".join(p.strip() for p in prefix[1:] if p.strip())
                else:
                    acc_num = None
                    inv_name = ", ".join(p.strip() for p in prefix if p.strip())
                if not inv_name and symbol_raw:
                    inv_name = symbol_raw
                if not inv_name:
                    j += 1
                    continue

                holdings.append(
                    ParsedCsvHolding(
                        account_number=acc_num,
                        plan_name=None,
                        security_name=inv_name[:255],
                        ticker_symbol=symbol_raw[:32] if symbol_raw else None,
                        shares=shares_val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
                        price=price_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        total_value=total_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        cost_basis=None,
                        asset_class=_infer_holding_asset_class(inv_name, symbol_raw),
                    )
                )
                j += 1
            break

        # Format C: Fidelity Positions CSV
        # Account Number,Account Name,Symbol,Description,Quantity,Last Price,...,Current Value,...,Cost Basis Total,...
        if (
            "symbol" in hset
            and "current value" in hset
            and ("quantity" in hset or "shares" in hset)
            and ("description" in hset or "security description" in hset)
        ):
            detected_preset = "fidelity"
            hmap = {h: i for i, h in enumerate(norm_hdr) if h}
            acc_num_idx = hmap.get("account number")
            acc_name_idx = hmap.get("account name")
            sym_idx = hmap.get("symbol")
            desc_idx = hmap.get("description") if "description" in hmap else hmap.get("security description")
            qty_idx = hmap.get("quantity") if "quantity" in hmap else hmap.get("shares")
            price_idx = hmap.get("last price")
            val_idx = hmap.get("current value")
            cb_idx = hmap.get("cost basis total")
            j = idx + 1
            while j < len(all_rows):
                row = all_rows[j]
                if not row or not any(c.strip() for c in row):
                    j += 1
                    continue
                sym_raw = _cell(row, sym_idx).replace("*", "").strip().upper()
                desc_raw = _cell(row, desc_idx).strip()
                # Skip Fidelity disclaimer/footer or Pending Activity lines
                if (
                    not sym_raw
                    or "pending activity" in sym_raw.lower()
                    or sym_raw.lower().startswith("the data")
                    or sym_raw.lower().startswith("date downloaded")
                ):
                    j += 1
                    continue
                total_val = _parse_amount(_cell(row, val_idx))
                if total_val is None:
                    j += 1
                    continue
                shares_val = _parse_amount(_cell(row, qty_idx))
                price_val = _parse_amount(_cell(row, price_idx))
                cb_val = _parse_amount(_cell(row, cb_idx)) if cb_idx is not None else None
                if shares_val is None:
                    # Core money market cash positions sometimes omit Quantity (1 USD per share)
                    if sym_raw in _KNOWN_CASH_TICKERS or "money market" in desc_raw.lower():
                        shares_val = total_val
                        price_val = Decimal("1.0000")
                    else:
                        j += 1
                        continue
                if price_val is None:
                    price_val = (total_val / shares_val) if shares_val != _ZERO else _ZERO
                acc_name_raw = _cell(row, acc_name_idx) or None
                acc_num_raw = _cell(row, acc_num_idx) or None
                if acc_name_raw and not suggested_name:
                    suggested_name = acc_name_raw
                    suggested_subtype = _infer_retirement_subtype(acc_name_raw)

                sec_name = desc_raw or sym_raw
                holdings.append(
                    ParsedCsvHolding(
                        account_number=acc_num_raw,
                        plan_name=acc_name_raw,
                        security_name=sec_name[:255],
                        ticker_symbol=sym_raw[:32],
                        shares=shares_val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
                        price=price_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        total_value=total_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                        cost_basis=(
                            cb_val.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
                            if cb_val is not None
                            else None
                        ),
                        asset_class=_infer_holding_asset_class(sec_name, sym_raw),
                    )
                )
                j += 1
            break

        idx += 1

    return holdings, detected_preset, suggested_name, suggested_subtype


def _detect_preset_for_header_row(
    norm_headers: list[str],
) -> str | None:
    """Return a matched bank preset ID if `norm_headers` matches a known bank signature."""
    hset = set(h for h in norm_headers if h)
    if not hset:
        return None

    # Apple Card: Transaction Date, Clearing Date, Description, Merchant, Category, Type, Amount (USD)
    if (
        "transaction date" in hset
        and "clearing date" in hset
        and ("amount (usd)" in hset or ("merchant" in hset and "type" in hset))
    ):
        return "apple_card"

    # TD Canada Trust EasyWeb (headered): Date, Description, Withdrawals, Deposits[, Balance]
    if {"date", "description", "withdrawals", "deposits"}.issubset(hset):
        return "td_canada"

    # Citi Credit Card / Checking: Status, Date, Description, Debit, Credit
    if {"date", "description", "debit", "credit"}.issubset(hset) and (
        "status" in hset or "member name" in hset
    ):
        return "citi"

    # Bank of America Checking/Savings: Date, Description, Amount, Running Bal.
    if {"date", "description", "amount"}.issubset(hset) and (
        "running bal." in hset or "running bal" in hset or "running balance" in hset
    ):
        return "bofa"

    # Bank of America Credit Card: Posted Date, Reference Number, Payee, Address, Amount
    if {"posted date", "payee", "amount"}.issubset(hset) and (
        "reference number" in hset or "address" in hset
    ):
        return "bofa"

    # Chase Credit Card: Transaction Date, Post Date, Description, Category, Type, Amount
    if {"transaction date", "post date", "description", "amount"}.issubset(hset):
        return "chase"

    # Chase Checking: Posting Date, Description, Amount, Type, Balance (often with Details)
    if {"posting date", "description", "amount"}.issubset(hset) and (
        "balance" in hset or "details" in hset or "type" in hset
    ):
        return "chase"

    # Vanguard (check before Fidelity because Vanguard 401(k) includes both Trade Date and Run Date)
    if "trade date" in hset and (
        "net amount" in hset
        or "dollar amount" in hset
        or "principal amount" in hset
        or "transaction description" in hset
        or "transaction activity" in hset
        or "investment name" in hset
    ):
        return "vanguard"

    # Fidelity Brokerage / CMA: Run Date, Action, Symbol, Description/Security Description, Amount ($)
    if "run date" in hset and (
        "amount ($)" in hset or "action" in hset or "amount" in hset
    ):
        return "fidelity"

    # Fidelity Credit Card (Elan): Date, Transaction, Name, Memo, Amount
    if {"date", "transaction", "name", "memo", "amount"}.issubset(hset):
        return "fidelity"

    # American Express: Date, Description, Amount (+ optional Card Member / Extended Details)
    if {"date", "description", "amount"}.issubset(hset) and (
        "card member" in hset
        or "appears on your statement as" in hset
        or "extended details" in hset
        or norm_headers == ["date", "description", "amount"]
    ):
        return "amex"

    return None


def _map_columns_for_preset(
    preset_id: str,
    raw_headers: list[str],
    norm_headers: list[str],
) -> tuple[dict[str, int | None], dict[str, str | None]] | None:
    """Resolve column indices and human-readable names for a candidate header row."""
    header_map: dict[str, int] = {}
    for idx, h in enumerate(norm_headers):
        if h and h not in header_map:
            header_map[h] = idx

    if preset_id == "apple_card":
        date_idx = _pick_col(header_map, ("clearing date", "transaction date", "date"))
        auth_idx = _pick_col(header_map, ("transaction date",))
        desc_idx = _pick_col(header_map, ("description", "merchant"))
        merch_idx = _pick_col(header_map, ("merchant", "description"))
        amt_idx = _pick_col(header_map, ("amount (usd)", "amount"))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("type",))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = None
        symbol_idx = None
    elif preset_id == "chase":
        date_idx = _pick_col(header_map, ("post date", "posting date", "transaction date", "date"))
        auth_idx = _pick_col(header_map, ("transaction date",))
        desc_idx = _pick_col(header_map, ("description",))
        merch_idx = _pick_col(header_map, ("description",))
        amt_idx = _pick_col(header_map, ("amount",))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("type", "details"))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = _pick_col(header_map, ("memo",))
        symbol_idx = None
    elif preset_id == "amex":
        date_idx = _pick_col(header_map, ("date", "transaction date"))
        auth_idx = None
        desc_idx = _pick_col(header_map, ("description", "appears on your statement as"))
        merch_idx = _pick_col(header_map, ("description",))
        amt_idx = _pick_col(header_map, ("amount",))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("type",))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = _pick_col(header_map, ("extended details",))
        symbol_idx = None
    elif preset_id == "citi":
        date_idx = _pick_col(header_map, ("date", "transaction date"))
        auth_idx = None
        desc_idx = _pick_col(header_map, ("description",))
        merch_idx = _pick_col(header_map, ("description",))
        amt_idx = _pick_col(header_map, ("amount",))
        debit_idx = _pick_col(header_map, ("debit",))
        credit_idx = _pick_col(header_map, ("credit",))
        type_idx = _pick_col(header_map, ("status", "type"))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = None
        symbol_idx = None
    elif preset_id == "bofa":
        date_idx = _pick_col(header_map, ("date", "posted date", "transaction date"))
        auth_idx = None
        desc_idx = _pick_col(header_map, ("description", "payee"))
        merch_idx = _pick_col(header_map, ("payee", "description"))
        amt_idx = _pick_col(header_map, ("amount",))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("type",))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = None
        symbol_idx = None
    elif preset_id == "fidelity":
        date_idx = _pick_col(header_map, ("run date", "date", "settlement date"))
        auth_idx = _pick_col(header_map, ("run date", "trade date"))
        desc_idx = _pick_col(header_map, ("description", "security description", "name", "action"))
        merch_idx = _pick_col(header_map, ("name", "security description", "description", "action"))
        amt_idx = _pick_col(header_map, ("amount ($)", "amount", "net amount"))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("action", "transaction", "type"))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = _pick_col(header_map, ("memo",))
        symbol_idx = _pick_col(header_map, ("symbol",))
    elif preset_id == "vanguard":
        date_idx = _pick_col(header_map, ("settlement date", "trade date", "run date", "date"))
        auth_idx = _pick_col(header_map, ("trade date",))
        desc_idx = _pick_col(
            header_map, ("transaction description", "investment name", "description")
        )
        merch_idx = _pick_col(
            header_map,
            ("investment name", "transaction description", "transaction activity", "transaction type"),
        )
        amt_idx = _pick_col(header_map, ("net amount", "dollar amount", "principal amount", "amount"))
        debit_idx = None
        credit_idx = None
        type_idx = _pick_col(header_map, ("transaction type", "transaction activity", "type"))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = None
        symbol_idx = _pick_col(header_map, ("symbol",))
    elif preset_id == "td_canada":
        date_idx = _pick_col(header_map, ("date", "transaction date"))
        auth_idx = None
        desc_idx = _pick_col(header_map, ("description",))
        merch_idx = _pick_col(header_map, ("description",))
        amt_idx = _pick_col(header_map, ("amount",))
        debit_idx = _pick_col(header_map, ("withdrawals", "withdrawal", "debit"))
        credit_idx = _pick_col(header_map, ("deposits", "deposit", "credit"))
        type_idx = _pick_col(header_map, ("type",))
        cat_idx = _pick_col(header_map, ("category",))
        memo_idx = None
        symbol_idx = None
    else:
        date_idx = _pick_col(header_map, _GENERIC_DATE_HEADERS)
        auth_idx = _pick_col(header_map, _GENERIC_AUTH_DATE_HEADERS)
        desc_idx = _pick_col(header_map, _GENERIC_DESC_HEADERS)
        merch_idx = _pick_col(header_map, _GENERIC_MERCHANT_HEADERS)
        amt_idx = _pick_col(header_map, _GENERIC_AMOUNT_HEADERS)
        debit_idx = _pick_col(header_map, _GENERIC_DEBIT_HEADERS)
        credit_idx = _pick_col(header_map, _GENERIC_CREDIT_HEADERS)
        type_idx = _pick_col(header_map, _GENERIC_TYPE_HEADERS)
        cat_idx = _pick_col(header_map, _GENERIC_CATEGORY_HEADERS)
        memo_idx = _pick_col(header_map, ("memo",))
        symbol_idx = _pick_col(header_map, ("symbol",))

    has_amount = amt_idx is not None or (debit_idx is not None or credit_idx is not None)
    if date_idx is None or desc_idx is None or not has_amount:
        return None

    col_indices: dict[str, int | None] = {
        "date": date_idx,
        "authorized_date": auth_idx,
        "description": desc_idx,
        "merchant": merch_idx,
        "amount": amt_idx,
        "debit": debit_idx,
        "credit": credit_idx,
        "type": type_idx,
        "category": cat_idx,
        "memo": memo_idx,
        "symbol": symbol_idx,
    }
    col_names: dict[str, str | None] = {
        key: (raw_headers[idx].strip() if idx is not None and idx < len(raw_headers) else None)
        for key, idx in col_indices.items()
        if key in {"date", "authorized_date", "description", "merchant", "amount", "debit", "credit", "type", "category"}
    }
    return col_indices, col_names


def _find_header_and_preset(
    all_rows: list[list[str]],
    preset_hint: str | None,
) -> tuple[str, int, list[str], dict[str, int | None], dict[str, str | None]]:
    """Locate the transaction header row (skipping leading summary/preamble lines) and detect preset."""
    normalized_hint = (preset_hint or "").strip().lower()
    if normalized_hint in {"", "auto"}:
        explicit_preset: str | None = None
    elif normalized_hint in BANK_CSV_PRESETS:
        explicit_preset = normalized_hint
    else:
        explicit_preset = resolve_csv_preset_by_name(normalized_hint)["id"]

    scan_limit = min(len(all_rows), 50)

    # Pass 1: Look for an exact known bank header signature
    for row_idx in range(scan_limit):
        raw_headers = [c.replace("\ufeff", "").strip() for c in all_rows[row_idx]]
        norm_headers = [_norm_header(c) for c in raw_headers]
        if not any(norm_headers):
            continue
        detected = _detect_preset_for_header_row(norm_headers)
        if detected is not None:
            target_preset = explicit_preset or detected
            mapped = _map_columns_for_preset(target_preset, raw_headers, norm_headers)
            if mapped is None and target_preset != detected:
                mapped = _map_columns_for_preset(detected, raw_headers, norm_headers)
            if mapped is not None:
                return target_preset, row_idx, raw_headers, mapped[0], mapped[1]

    # Pass 2: Look for any generic bank header row (date + description + amount/debit/credit)
    for row_idx in range(scan_limit):
        raw_headers = [c.replace("\ufeff", "").strip() for c in all_rows[row_idx]]
        norm_headers = [_norm_header(c) for c in raw_headers]
        if not any(norm_headers):
            continue
        target_preset = explicit_preset or "generic"
        mapped = _map_columns_for_preset(target_preset, raw_headers, norm_headers)
        if mapped is None and target_preset != "generic":
            mapped = _map_columns_for_preset("generic", raw_headers, norm_headers)
        if mapped is not None:
            return target_preset, row_idx, raw_headers, mapped[0], mapped[1]

    raise ValueError(
        "Could not detect a valid CSV header row. Expected columns such as "
        "Date, Description, and Amount (or Debit/Credit)."
    )


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def parse_csv_rows(
    csv_text: str,
    preset_hint: str | None = None,
    invert_signs: bool | None = None,
) -> ParsedCsvResult:
    """Parse a CSV bank statement string into normalized transaction rows."""
    cleaned_text = (csv_text or "").lstrip("\ufeff")
    if not cleaned_text.strip():
        raise ValueError("CSV content is empty.")

    reader = csv.reader(io.StringIO(cleaned_text))
    all_rows = list(reader)
    if not all_rows:
        raise ValueError("CSV content is empty.")

    # Extract any embedded investment Holdings / Positions section (Vanguard 401k/Retail, Fidelity Positions)
    holdings, holdings_preset, suggested_acc_name, suggested_acc_subtype = (
        _extract_holdings_from_rows(all_rows)
    )
    total_holdings_value = sum((h.total_value for h in holdings), _ZERO)

    # Auto-detect headerless TD Canada Trust EasyWeb CSVs (MM/DD/YYYY,Description,Withdrawals,Deposits[,Balance])
    first_non_empty = next((r for r in all_rows if any(c.strip() for c in r)), None)
    if (
        not holdings
        and first_non_empty is not None
        and len(first_non_empty) in (4, 5)
        and _parse_date(first_non_empty[0]) is not None
    ):
        synthetic_headers = ["Date", "Description", "Withdrawals", "Deposits"]
        if len(first_non_empty) == 5:
            synthetic_headers.append("Balance")
        all_rows = [synthetic_headers, *all_rows]
        if not preset_hint or preset_hint.strip().lower() in {"", "auto"}:
            preset_hint = "td_canada"

    try:
        detected_preset, header_row_idx, raw_headers, col_idx, col_mapping = (
            _find_header_and_preset(all_rows, preset_hint)
        )
    except ValueError:
        if holdings:
            # Valid holdings-only CSV (e.g., Fidelity Positions CSV or Vanguard Holdings-only export)
            effective_preset = holdings_preset or (
                preset_hint.strip().lower()
                if preset_hint and preset_hint.strip().lower() in BANK_CSV_PRESETS
                else "vanguard"
            )
            preset_meta = BANK_CSV_PRESETS.get(effective_preset, BANK_CSV_PRESETS["generic"])
            return ParsedCsvResult(
                detected_preset=effective_preset,
                preset_name=preset_meta["name"],
                invert_signs_applied=False,
                column_mapping={},
                rows=[],
                skipped_rows=0,
                warnings=[],
                total_inflows=_ZERO,
                total_outflows=_ZERO,
                min_date=None,
                max_date=None,
                holdings=holdings,
                total_holdings_value=total_holdings_value,
                suggested_account_name=suggested_acc_name,
                suggested_account_subtype=suggested_acc_subtype,
            )
        raise

    preset_meta = BANK_CSV_PRESETS.get(detected_preset, BANK_CSV_PRESETS["generic"])

    using_split_debit_credit = (
        col_idx["amount"] is None
        and (col_idx["debit"] is not None or col_idx["credit"] is not None)
    )
    if invert_signs is not None:
        invert_signs_applied = bool(invert_signs)
    else:
        invert_signs_applied = bool(preset_meta["default_invert_signs"]) and not using_split_debit_credit

    parsed_rows: list[ParsedCsvRow] = []
    skipped_rows = 0
    warnings: list[str] = []
    occurrence_counter: dict[tuple[str, str, str], int] = defaultdict(int)
    total_inflows = _ZERO
    total_outflows = _ZERO
    min_date: date | None = None
    max_date: date | None = None

    for line_offset, row in enumerate(all_rows[header_row_idx + 1 :], start=header_row_idx + 2):
        # Ignore completely blank rows
        if not row or not any(c.strip() for c in row):
            continue

        # Parse posted_date (with authorized_date fallback, e.g., Apple Card blank Clearing Date)
        raw_date = _cell(row, col_idx["date"])
        raw_auth_date = _cell(row, col_idx["authorized_date"])
        posted_date = _parse_date(raw_date)
        authorized_date = _parse_date(raw_auth_date)
        if posted_date is None and authorized_date is not None:
            posted_date = authorized_date
        if authorized_date is None:
            authorized_date = posted_date

        if posted_date is None:
            skipped_rows += 1
            if len(warnings) < 10:
                preview_cell = (row[0] if row else "").strip()[:48]
                warnings.append(
                    f"Line {line_offset}: skipped non-transaction or invalid date row ('{preview_cell}')."
                )
            continue

        # Parse normalized amount (+inflow, -outflow)
        if not using_split_debit_credit and col_idx["amount"] is not None:
            amt = _parse_amount(_cell(row, col_idx["amount"]))
            if amt is None:
                skipped_rows += 1
                if len(warnings) < 10:
                    desc_preview = _cell(row, col_idx["description"])[:48]
                    warnings.append(
                        f"Line {line_offset}: skipped row with missing/invalid amount ('{desc_preview}')."
                    )
                continue
            if invert_signs_applied:
                amt = -amt
        else:
            debit_val = _parse_amount(_cell(row, col_idx["debit"]))
            credit_val = _parse_amount(_cell(row, col_idx["credit"]))
            if debit_val is None and credit_val is None:
                skipped_rows += 1
                if len(warnings) < 10:
                    desc_preview = _cell(row, col_idx["description"])[:48]
                    warnings.append(
                        f"Line {line_offset}: skipped row with empty Debit and Credit columns ('{desc_preview}')."
                    )
                continue
            amt = _ZERO
            if debit_val is not None:
                amt -= abs(debit_val)
            if credit_val is not None:
                amt += abs(credit_val)
            if invert_signs_applied:
                amt = -amt

        # Normalize description & merchant name
        desc_cell = _cell(row, col_idx["description"])
        merch_cell = _cell(row, col_idx["merchant"])
        type_cell = _cell(row, col_idx["type"])
        cat_cell = _cell(row, col_idx["category"])
        memo_cell = _cell(row, col_idx["memo"])
        symbol_cell = _cell(row, col_idx["symbol"])

        if detected_preset == "fidelity":
            if col_idx["symbol"] is not None:
                # Fidelity Brokerage / CMA: combine Action + Symbol + Description cleanly
                parts = [p for p in (type_cell, symbol_cell, desc_cell) if p]
                raw_desc = " - ".join(parts) if parts else "Fidelity Transaction"
                merchant_name = desc_cell or type_cell or symbol_cell or raw_desc
            else:
                # Fidelity Credit Card (Elan): Name + Memo
                parts = [p for p in (merch_cell or desc_cell, memo_cell) if p]
                raw_desc = " - ".join(parts) if parts else "Fidelity Transaction"
                merchant_name = merch_cell or desc_cell or raw_desc
        elif detected_preset == "vanguard":
            parts = [p for p in (type_cell, symbol_cell, merch_cell, desc_cell) if p]
            # Deduplicate adjacent identical labels
            deduped: list[str] = []
            for p in parts:
                if p not in deduped:
                    deduped.append(p)
            raw_desc = " - ".join(deduped) if deduped else "Vanguard Transaction"
            merchant_name = merch_cell or desc_cell or type_cell or raw_desc
        else:
            raw_desc = desc_cell or merch_cell
            merchant_name = merch_cell or desc_cell

        if not raw_desc:
            skipped_rows += 1
            if len(warnings) < 10:
                warnings.append(f"Line {line_offset}: skipped row with empty description.")
            continue

        # Derive Plaid PFC hints for high-precision categorization & transfer matching
        plaid_pfc_primary: str | None = None
        plaid_pfc_detailed: str | None = None
        category_hint = cat_cell or None
        type_hint = type_cell or None

        lower_type = type_cell.lower()
        lower_cat = cat_cell.lower()

        # Apple Card (and Chase Credit Card) Type == "Payment" -> Credit Card Payment
        if lower_type == "payment" or (
            detected_preset == "apple_card" and lower_cat == "payment"
        ):
            plaid_pfc_primary = "LOAN_PAYMENTS"
            plaid_pfc_detailed = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
            category_hint = "Credit Card Payment"
        elif lower_cat in _CSV_CATEGORY_TO_PFC:
            plaid_pfc_primary, plaid_pfc_detailed = _CSV_CATEGORY_TO_PFC[lower_cat]

        # Build deterministic per-row idempotency hash with occurrence_index
        canonical_amt_str = _fmt_money(amt)
        occ_key = (posted_date.isoformat(), canonical_amt_str, raw_desc.strip().lower())
        occurrence_index = occurrence_counter[occ_key]
        occurrence_counter[occ_key] += 1
        row_hash = _build_row_hash(posted_date, amt, raw_desc, occurrence_index)

        raw_row_dict = {
            (raw_headers[i] if i < len(raw_headers) else f"col_{i}"): val.strip()
            for i, val in enumerate(row)
        }

        parsed_rows.append(
            ParsedCsvRow(
                posted_date=posted_date,
                authorized_date=authorized_date,
                merchant_name=merchant_name[:255] if merchant_name else None,
                raw_description=raw_desc[:512],
                amount=amt.quantize(_FOUR_DP, rounding=ROUND_HALF_UP),
                category_hint=category_hint,
                type_hint=type_hint,
                plaid_pfc_primary=plaid_pfc_primary,
                plaid_pfc_detailed=plaid_pfc_detailed,
                row_hash=row_hash,
                occurrence_index=occurrence_index,
                raw_row=raw_row_dict,
            )
        )

        if amt > 0:
            total_inflows += amt
        elif amt < 0:
            total_outflows += abs(amt)

        if min_date is None or posted_date < min_date:
            min_date = posted_date
        if max_date is None or posted_date > max_date:
            max_date = posted_date

    return ParsedCsvResult(
        detected_preset=detected_preset,
        preset_name=preset_meta["name"],
        invert_signs_applied=invert_signs_applied,
        column_mapping=col_mapping,
        rows=parsed_rows,
        skipped_rows=skipped_rows,
        warnings=warnings,
        total_inflows=total_inflows,
        total_outflows=total_outflows,
        min_date=min_date,
        max_date=max_date,
        holdings=holdings,
        total_holdings_value=total_holdings_value,
        suggested_account_name=suggested_acc_name,
        suggested_account_subtype=suggested_acc_subtype,
    )


def _fmt_shares(value: Decimal) -> str:
    text = f"{value.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_csv_preview(
    csv_text: str,
    preset_hint: str | None = None,
    invert_signs: bool | None = None,
) -> dict[str, Any]:
    """Parse a CSV statement and return a structured dry-run preview (first 20 normalized rows + holdings)."""
    parsed = parse_csv_rows(
        csv_text=csv_text,
        preset_hint=preset_hint,
        invert_signs=invert_signs,
    )
    sample_rows = [
        {
            "posted_date": r.posted_date.isoformat(),
            "authorized_date": r.authorized_date.isoformat() if r.authorized_date else None,
            "merchant_name": r.merchant_name,
            "raw_description": r.raw_description,
            "amount": _fmt_money(r.amount),
            "category_hint": r.category_hint,
            "type_hint": r.type_hint,
            "is_duplicate": False,
        }
        for r in parsed.rows[:20]
    ]
    holdings_out = [
        {
            "account_number": h.account_number,
            "plan_name": h.plan_name,
            "security_name": h.security_name,
            "ticker_symbol": h.ticker_symbol,
            "shares": _fmt_shares(h.shares),
            "price": _fmt_money(h.price),
            "total_value": _fmt_money(h.total_value),
            "cost_basis": _fmt_money(h.cost_basis) if h.cost_basis is not None else None,
            "asset_class": h.asset_class,
        }
        for h in parsed.holdings
    ]
    return {
        "detected_preset": parsed.detected_preset,
        "preset_name": parsed.preset_name,
        "invert_signs_applied": parsed.invert_signs_applied,
        "column_mapping": parsed.column_mapping,
        "total_rows": len(parsed.rows) + parsed.skipped_rows,
        "valid_rows": len(parsed.rows),
        "skipped_rows": parsed.skipped_rows,
        "duplicate_rows": 0,
        "warnings": parsed.warnings,
        "date_range": {
            "min_date": parsed.min_date.isoformat() if parsed.min_date else None,
            "max_date": parsed.max_date.isoformat() if parsed.max_date else None,
        },
        "total_inflows": _fmt_money(parsed.total_inflows),
        "total_outflows": _fmt_money(parsed.total_outflows),
        "sample_rows": sample_rows,
        "holdings": holdings_out,
        "total_holdings_value": _fmt_money(parsed.total_holdings_value),
        "suggested_account_name": parsed.suggested_account_name,
        "suggested_account_subtype": parsed.suggested_account_subtype,
    }


async def find_existing_csv_external_ids(
    db: AsyncSession,
    account_id: uuid.UUID,
    row_hashes: list[str],
) -> set[str]:
    """Return the subset of `csv:{account_id}:{row_hash}` external_tx_ids already in the DB."""
    if not row_hashes:
        return set()
    ext_ids = [build_csv_external_tx_id(account_id, h) for h in row_hashes]
    existing: set[str] = set()
    chunk_size = 500
    for i in range(0, len(ext_ids), chunk_size):
        chunk = ext_ids[i : i + chunk_size]
        result = await db.execute(
            select(Transaction.external_tx_id).where(
                Transaction.external_tx_id.in_(chunk)
            )
        )
        for ext_id in result.scalars().all():
            if ext_id is not None:
                existing.add(ext_id)
    return existing


async def commit_csv_import(
    db: AsyncSession,
    household_id: uuid.UUID,
    csv_text: str,
    account_id: uuid.UUID | None = None,
    new_account: dict[str, Any] | None = None,
    preset: str | None = None,
    invert_signs: bool | None = None,
) -> dict[str, Any]:
    """Atomically import a parsed CSV statement into a household-owned account and enrich it."""
    if account_id is None and new_account is None:
        raise ValueError("Either account_id or new_account must be provided.")
    if account_id is not None and new_account is not None:
        raise ValueError("Provide either account_id or new_account, not both.")

    # Parse CSV first so invalid CSVs never create stray manual accounts
    parsed = parse_csv_rows(
        csv_text=csv_text,
        preset_hint=preset,
        invert_signs=invert_signs,
    )

    if account_id is not None:
        acc_result = await db.execute(
            select(Account).where(
                Account.id == account_id,
                Account.household_id == household_id,
            )
        )
        account = acc_result.scalar_one_or_none()
        if account is None:
            raise LookupError("Account not found")
    else:
        assert new_account is not None
        acc_name = str(new_account.get("name") or "").strip()
        if not acc_name:
            raise ValueError("New account name must not be blank.")
        acc_type = str(new_account.get("type") or "").strip().upper()
        valid_types = {t.value for t in AccountType}
        if acc_type not in valid_types:
            raise ValueError(f"Invalid account type '{acc_type}'.")

        raw_balance = new_account.get("current_balance")
        balance_explicitly_provided = (
            raw_balance is not None and str(raw_balance).strip() != ""
        )
        if not balance_explicitly_provided:
            balance = _ZERO
        elif isinstance(raw_balance, Decimal):
            balance = raw_balance
        else:
            parsed_bal = _parse_amount(str(raw_balance))
            if parsed_bal is None:
                raise ValueError("Invalid current_balance value.")
            balance = parsed_bal
        balance = balance.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)

        default_subtype_map = {
            AccountType.DEPOSITORY.value: "checking",
            AccountType.CREDIT.value: "credit card",
            AccountType.INVESTMENT.value: "brokerage",
            AccountType.LOAN.value: "loan",
        }
        subtype_val = new_account.get("subtype")
        if subtype_val and str(subtype_val).strip():
            subtype = str(subtype_val).strip()[:64]
        elif acc_type == AccountType.INVESTMENT.value and parsed.suggested_account_subtype:
            subtype = parsed.suggested_account_subtype[:64]
        elif acc_type == AccountType.INVESTMENT.value:
            subtype = _infer_retirement_subtype(acc_name) or default_subtype_map[acc_type]
        else:
            subtype = default_subtype_map[acc_type]
        mask_val = new_account.get("mask")
        mask = str(mask_val).strip()[:16] if mask_val else None
        raw_currency = new_account.get("currency")
        if raw_currency is None or str(raw_currency).strip() == "":
            acc_currency = "USD"
        else:
            norm_cur = normalize_currency(str(raw_currency))
            if norm_cur is None:
                raise ValueError(f"Invalid currency code '{raw_currency}'.")
            acc_currency = norm_cur

        account = Account(
            id=uuid.uuid4(),
            connection_id=None,
            household_id=household_id,
            external_account_id=None,
            name=acc_name[:255],
            official_name=acc_name[:255],
            mask=mask,
            type=acc_type,
            subtype=subtype,
            currency=acc_currency,
            current_balance=balance,
            available_balance=None,
            credit_limit=None,
            is_hidden=False,
        )
        snapshot = AccountBalanceSnapshot(
            id=uuid.uuid4(),
            account_id=account.id,
            as_of_date=date.today(),
            current_balance=balance,
            available_balance=None,
            currency=acc_currency,
        )
        db.add(account)
        db.add(snapshot)
        await db.flush()

    tx_currency = normalize_currency(account.currency) or "USD"

    existing_ext_ids = await find_existing_csv_external_ids(
        db=db,
        account_id=account.id,
        row_hashes=[r.row_hash for r in parsed.rows],
    )

    rows_imported = 0
    duplicates_skipped = 0

    for row in parsed.rows:
        ext_tx_id = build_csv_external_tx_id(account.id, row.row_hash)
        if ext_tx_id in existing_ext_ids:
            duplicates_skipped += 1
            continue
        existing_ext_ids.add(ext_tx_id)

        tx = Transaction(
            id=uuid.uuid4(),
            account_id=account.id,
            external_tx_id=ext_tx_id,
            pending_transaction_id=None,
            authorized_date=row.authorized_date,
            posted_date=row.posted_date,
            merchant_name=row.merchant_name,
            raw_description=row.raw_description,
            amount=row.amount,
            currency=tx_currency,
            is_pending=False,
            cash_flow_type=(
                CashFlowType.INCOME.value if row.amount > 0 else CashFlowType.EXPENSE.value
            ),
            plaid_pfc_primary=row.plaid_pfc_primary,
            plaid_pfc_detailed=row.plaid_pfc_detailed,
            raw_payload={
                "source": "csv_import",
                "preset": parsed.detected_preset,
                "category_hint": row.category_hint,
                "type_hint": row.type_hint,
                "raw_row": row.raw_row,
            },
        )
        db.add(tx)
        rows_imported += 1

    await db.flush()

    # Persist any parsed investment holdings snapshot (e.g., Vanguard 401k/Retail OfxDownload.csv, Fidelity Positions)
    holdings_imported = 0
    if parsed.holdings:
        today_dt = date.today()
        # For manual CSV investment accounts, replace stale holdings with the latest uploaded snapshot
        if account.connection_id is None:
            await db.execute(delete(Holding).where(Holding.account_id == account.id))

        # Deduplicate holdings sharing the same security key within one CSV (summing shares/value)
        aggregated_holdings: dict[str, ParsedCsvHolding] = {}
        for h in parsed.holdings:
            if h.ticker_symbol:
                sec_ext_id = f"csv:{h.ticker_symbol.strip().upper()}"
            else:
                slug = hashlib.sha256(
                    f"{h.security_name.strip().lower()}|{tx_currency}".encode("utf-8")
                ).hexdigest()[:20]
                sec_ext_id = f"csv:fund:{slug}"
            if sec_ext_id in aggregated_holdings:
                prev = aggregated_holdings[sec_ext_id]
                new_shares = (prev.shares + h.shares).quantize(
                    Decimal("0.00000001"), rounding=ROUND_HALF_UP
                )
                new_val = (prev.total_value + h.total_value).quantize(
                    _FOUR_DP, rounding=ROUND_HALF_UP
                )
                new_cb = (
                    (prev.cost_basis + h.cost_basis).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
                    if prev.cost_basis is not None and h.cost_basis is not None
                    else (prev.cost_basis or h.cost_basis)
                )
                aggregated_holdings[sec_ext_id] = ParsedCsvHolding(
                    account_number=prev.account_number or h.account_number,
                    plan_name=prev.plan_name or h.plan_name,
                    security_name=prev.security_name,
                    ticker_symbol=prev.ticker_symbol or h.ticker_symbol,
                    shares=new_shares,
                    price=h.price if h.price != _ZERO else prev.price,
                    total_value=new_val,
                    cost_basis=new_cb,
                    asset_class=prev.asset_class,
                )
            else:
                aggregated_holdings[sec_ext_id] = h

        for sec_ext_id, h in aggregated_holdings.items():
            sec = (
                await db.execute(
                    select(Security).where(Security.external_security_id == sec_ext_id)
                )
            ).scalar_one_or_none()
            if sec is None:
                sec = Security(
                    id=uuid.uuid4(),
                    external_security_id=sec_ext_id,
                    ticker_symbol=h.ticker_symbol,
                    name=h.security_name[:255],
                    asset_class=h.asset_class,
                    currency=tx_currency,
                    close_price=h.price,
                    close_price_as_of=today_dt,
                )
                db.add(sec)
                await db.flush()
            else:
                sec.close_price = h.price
                sec.close_price_as_of = today_dt
                if h.ticker_symbol and not sec.ticker_symbol:
                    sec.ticker_symbol = h.ticker_symbol

            existing_holding = (
                await db.execute(
                    select(Holding).where(
                        Holding.account_id == account.id,
                        Holding.security_id == sec.id,
                    )
                )
            ).scalar_one_or_none()
            if existing_holding is None:
                db.add(
                    Holding(
                        id=uuid.uuid4(),
                        account_id=account.id,
                        security_id=sec.id,
                        quantity=h.shares,
                        cost_basis=h.cost_basis,
                        institution_price=h.price,
                        market_value=h.total_value,
                    )
                )
            else:
                existing_holding.quantity = h.shares
                existing_holding.institution_price = h.price
                existing_holding.market_value = h.total_value
                if h.cost_basis is not None:
                    existing_holding.cost_basis = h.cost_basis

            existing_hsnap = (
                await db.execute(
                    select(HoldingSnapshot).where(
                        HoldingSnapshot.account_id == account.id,
                        HoldingSnapshot.security_id == sec.id,
                        HoldingSnapshot.as_of_date == today_dt,
                    )
                )
            ).scalar_one_or_none()
            if existing_hsnap is None:
                db.add(
                    HoldingSnapshot(
                        id=uuid.uuid4(),
                        account_id=account.id,
                        security_id=sec.id,
                        as_of_date=today_dt,
                        quantity=h.shares,
                        market_value=h.total_value,
                    )
                )
            else:
                existing_hsnap.quantity = h.shares
                existing_hsnap.market_value = h.total_value

            holdings_imported += 1

        # Update manual account balance & today's snapshot from total holdings market value
        should_set_holdings_balance = (
            (new_account is not None and not balance_explicitly_provided)
            or (new_account is None and account.connection_id is None)
        )
        if should_set_holdings_balance and parsed.total_holdings_value > _ZERO:
            bal_4dp = parsed.total_holdings_value.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
            account.current_balance = bal_4dp
            today_snap = (
                await db.execute(
                    select(AccountBalanceSnapshot).where(
                        AccountBalanceSnapshot.account_id == account.id,
                        AccountBalanceSnapshot.as_of_date == today_dt,
                    )
                )
            ).scalar_one_or_none()
            if today_snap is None:
                db.add(
                    AccountBalanceSnapshot(
                        id=uuid.uuid4(),
                        account_id=account.id,
                        as_of_date=today_dt,
                        current_balance=bal_4dp,
                        available_balance=None,
                        currency=tx_currency,
                    )
                )
            else:
                today_snap.current_balance = bal_4dp

        await db.flush()

    # Auto-derive current balance for newly created manual accounts when current_balance was omitted.
    # For CREDIT cards, walking chronologically with max(0, debt - amount) self-heals past any
    # pre-CSV statement payoff and lands on the unpaid balance of the current billing cycle.
    if (
        new_account is not None
        and not balance_explicitly_provided
        and parsed.rows
        and not parsed.holdings
    ):
        derived_balance: Decimal | None = None
        if account.type == AccountType.CREDIT.value:
            debt = _ZERO
            for r in sorted(parsed.rows, key=lambda item: item.posted_date):
                debt = max(_ZERO, debt - r.amount)
            derived_balance = debt.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
        else:
            # Check if raw CSV rows contained a running balance column (use latest row's balance)
            for r in sorted(parsed.rows, key=lambda item: item.posted_date, reverse=True):
                raw_row = r.raw_row or {}
                for k, v in raw_row.items():
                    if k and "balance" in k.lower() and v and str(v).strip():
                        cand = _parse_amount(str(v))
                        if cand is not None:
                            derived_balance = cand.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
                            break
                if derived_balance is not None:
                    break

        if derived_balance is not None:
            account.current_balance = derived_balance
            snapshot.current_balance = derived_balance
            await db.flush()

    transfers_paired = await pair_internal_transfers(db, household_id)
    transactions_categorized = await categorize_household_transactions(db, household_id)

    # Reconstruct historical balance snapshots for manual/CSV accounts so Net Worth includes them
    if account.connection_id is None and rows_imported > 0:
        from app.models.base import utcnow
        from app.services.sync_service import reconstruct_account_balance_snapshots

        await reconstruct_account_balance_snapshots(
            db,
            [account],
            utcnow().date(),
            force_rebuild=True,
        )

    await db.commit()

    return {
        "account_id": account.id,
        "account_name": account.name,
        "preset_used": parsed.detected_preset,
        "rows_imported": rows_imported,
        "duplicates_skipped": duplicates_skipped,
        "invalid_rows_skipped": parsed.skipped_rows,
        "transfers_paired": transfers_paired,
        "transactions_categorized": transactions_categorized,
        "holdings_imported": holdings_imported,
        "total_holdings_value": _fmt_money(parsed.total_holdings_value),
    }
