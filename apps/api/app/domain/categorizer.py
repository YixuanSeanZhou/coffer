"""Tier-1 (Plaid PFCv2 + deterministic merchant rules) and optional Tier-2 (ZDR LLM) categorizer.

Strictly enforces PII redaction prior to any external LLM call and NEVER overwrites
manual user overrides (`user_category_id`, `notes`, `is_excluded`, or `category_source='USER'`).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.seed import SYSTEM_CATEGORIES, seed_system_categories
from app.models.account import Account
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType, CategoryGroupType, CategorySource
from app.models.transaction import Transaction

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Deterministic PII Redaction (before any external LLM call)
# ---------------------------------------------------------------------------

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\b\d{3})[-.\s]\d{3}[-.\s]\d{4}\b"
)
_CARD_GROUPED_RE = re.compile(r"\b(?:\d{4}[-\s]){3}\d{4}\b")
_LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")
# Redact personal names following ACH/Zelle/Venmo/Wire TO/FROM/PAYEE directives.
# Avoid matching generic merchant phrases like "TO GO" or "FROM FARM".
_ACH_NAME_RE = re.compile(
    r"\b(TO|FROM|PAYEE|BENEFICIARY)\s+"
    r"(?!GO\b|HOME\b|WORK\b|SAVINGS\b|CHECKING\b|ACCOUNT\b|CARD\b|BANK\b|PAYROLL\b)"
    r"([A-Za-z][A-Za-z'-]{1,24}(?:\s+[A-Za-z][A-Za-z'-]{1,24}){0,2})",
    re.IGNORECASE,
)
_MULTI_SPACE_RE = re.compile(r"\s+")


def scrub_pii(text: str) -> str:
    """Scrub SSNs, emails, phone numbers, card/account numbers (>=6 digits), and ACH names."""
    if not text:
        return ""
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", text)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _CARD_GROUPED_RE.sub("[REDACTED_ACCOUNT]", cleaned)
    cleaned = _LONG_DIGITS_RE.sub("[REDACTED_NUMBER]", cleaned)
    cleaned = _ACH_NAME_RE.sub(lambda m: f"{m.group(1)} [REDACTED_NAME]", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


# ---------------------------------------------------------------------------
# Tier-1A: Comprehensive Plaid PFCv2 (detailed + primary) -> System Category
# ---------------------------------------------------------------------------

PLAID_PFC_TO_CATEGORY: dict[str, str] = {
    # INCOME (detailed)
    "INCOME_WAGES": "Salary & Payroll",
    "INCOME_SALARY": "Salary & Payroll",
    "INCOME_DIVIDENDS": "Dividends & Interest",
    "INCOME_INTEREST_EARNED": "Dividends & Interest",
    "INCOME_TAX_REFUND": "Refunds & Reimbursements",
    "INCOME_RETIREMENT_PENSION": "Other Income",
    "INCOME_UNEMPLOYMENT": "Other Income",
    "INCOME_OTHER_INCOME": "Other Income",
    # RENT_AND_UTILITIES (detailed)
    "RENT_AND_UTILITIES_RENT": "Housing & Rent",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "Utilities & Internet",
    "RENT_AND_UTILITIES_WATER": "Utilities & Internet",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "Utilities & Internet",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "Utilities & Internet",
    "RENT_AND_UTILITIES_OTHER_UTILITIES": "Utilities & Internet",
    "RENT_AND_UTILITIES_TELEPHONE": "Phone & Subscriptions",
    # LOAN_PAYMENTS (detailed)
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": "Housing & Rent",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "Credit Card Payment",
    "LOAN_PAYMENTS_CAR_PAYMENT": "Debt & Loan Payments",
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": "Debt & Loan Payments",
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "Debt & Loan Payments",
    "LOAN_PAYMENTS_OTHER_PAYMENT": "Debt & Loan Payments",
    # GENERAL_SERVICES (detailed)
    "GENERAL_SERVICES_INSURANCE": "Insurance",
    "GENERAL_SERVICES_EDUCATION": "Childcare & Education",
    "GENERAL_SERVICES_CHILDCARE": "Childcare & Education",
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING": "Debt & Loan Payments",
    "GENERAL_SERVICES_AUTOMOTIVE": "Transportation & Gas",
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL": "Work & Business",
    "GENERAL_SERVICES_POSTAGE_AND_SHIPPING": "Work & Business",
    "GENERAL_SERVICES_STORAGE": "Housing & Rent",
    "GENERAL_SERVICES_OTHER_GENERAL_SERVICES": "Shopping & Retail",
    # FOOD_AND_DRINK (detailed)
    "FOOD_AND_DRINK_GROCERIES": "Groceries",
    "FOOD_AND_DRINK_RESTAURANT": "Dining & Coffee",
    "FOOD_AND_DRINK_COFFEE": "Dining & Coffee",
    "FOOD_AND_DRINK_FAST_FOOD": "Dining & Coffee",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "Dining & Coffee",
    "FOOD_AND_DRINK_VENDING_MACHINES": "Dining & Coffee",
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": "Dining & Coffee",
    # TRANSPORTATION (detailed)
    "TRANSPORTATION_GAS": "Transportation & Gas",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "Transportation & Gas",
    "TRANSPORTATION_PUBLIC_TRANSIT": "Transportation & Gas",
    "TRANSPORTATION_PARKING": "Transportation & Gas",
    "TRANSPORTATION_TOLLS": "Transportation & Gas",
    "TRANSPORTATION_BIKES_AND_SCOOTERS": "Transportation & Gas",
    "TRANSPORTATION_OTHER_TRANSPORTATION": "Transportation & Gas",
    # TRAVEL (detailed)
    "TRAVEL_FLIGHTS": "Travel & Flights",
    "TRAVEL_LODGING": "Travel & Flights",
    "TRAVEL_RENTAL_CARS": "Travel & Flights",
    "TRAVEL_OTHER_TRAVEL": "Travel & Flights",
    # GENERAL_MERCHANDISE & HOME_IMPROVEMENT (detailed)
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_ELECTRONICS": "Shopping & Retail",
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_SUPERSTORES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS": "Shopping & Retail",
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_OFFICE_SUPPLIES": "Work & Business",
    "GENERAL_MERCHANDISE_PET_SUPPLIES": "Shopping & Retail",
    "GENERAL_MERCHANDISE_SPORTING_GOODS": "Shopping & Retail",
    "GENERAL_MERCHANDISE_TOBACCO_AND_VAPE": "Personal Care",
    "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE": "Shopping & Retail",
    "HOME_IMPROVEMENT_HARDWARE": "Shopping & Retail",
    "HOME_IMPROVEMENT_FURNITURE": "Shopping & Retail",
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": "Housing & Rent",
    "HOME_IMPROVEMENT_SECURITY": "Housing & Rent",
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": "Shopping & Retail",
    # ENTERTAINMENT (detailed)
    "ENTERTAINMENT_TV_AND_MOVIES": "Entertainment & Media",
    "ENTERTAINMENT_MUSIC_AND_AUDIO": "Entertainment & Media",
    "ENTERTAINMENT_VIDEO_GAMES": "Entertainment & Media",
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": "Entertainment & Media",
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": "Entertainment & Media",
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": "Entertainment & Media",
    # MEDICAL & PERSONAL_CARE (detailed)
    "MEDICAL_PRIMARY_CARE": "Health & Fitness",
    "MEDICAL_DENTAL_CARE": "Health & Fitness",
    "MEDICAL_EYE_CARE": "Health & Fitness",
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": "Health & Fitness",
    "MEDICAL_NURSING_CARE": "Health & Fitness",
    "MEDICAL_VETERINARY_SERVICES": "Health & Fitness",
    "MEDICAL_OTHER_MEDICAL": "Health & Fitness",
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "Health & Fitness",
    "PERSONAL_CARE_HAIR_AND_BEAUTY": "Personal Care",
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": "Personal Care",
    "PERSONAL_CARE_OTHER_PERSONAL_CARE": "Personal Care",
    # TRANSFERS (detailed — unpaired transfers/wires/brokerage contributions show in cash flow;
    # paired same-currency internal transfers and credit card payments are handled separately and excluded)
    "TRANSFER_IN_ACCOUNT_TRANSFER": "Transfers & Wires In",
    "TRANSFER_OUT_ACCOUNT_TRANSFER": "Transfers & Wires Out",
    "TRANSFER_IN_DEPOSIT": "Transfers & Wires In",
    "TRANSFER_OUT_WITHDRAWAL": "Transfers & Wires Out",
    "TRANSFER_OUT_WIRE": "Transfers & Wires Out",
    "TRANSFER_IN_WIRE": "Transfers & Wires In",
    "TRANSFER_IN_SAVINGS": "Transfers & Wires In",
    "TRANSFER_OUT_SAVINGS": "Transfers & Wires Out",
    "TRANSFER_IN_CASH_ADVANCES_AND_LOANS": "Transfers & Wires In",
    "TRANSFER_IN_OTHER_TRANSFER_IN": "Transfers & Wires In",
    "TRANSFER_OUT_OTHER_TRANSFER_OUT": "Transfers & Wires Out",
    "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS": "Transfers & Wires In",
    "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS": "Brokerage Contribution",
    # BANK_FEES (detailed)
    "BANK_FEES_ATM_FEES": "Debt & Loan Payments",
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": "Debt & Loan Payments",
    "BANK_FEES_INSUFFICIENT_FUNDS": "Debt & Loan Payments",
    "BANK_FEES_INTEREST_CHARGE": "Debt & Loan Payments",
    "BANK_FEES_OVERDRAFT_FEES": "Debt & Loan Payments",
    "BANK_FEES_OTHER_BANK_FEES": "Debt & Loan Payments",
    # Primary-level fallbacks
    "INCOME": "Other Income",
    "RENT_AND_UTILITIES": "Utilities & Internet",
    "LOAN_PAYMENTS": "Debt & Loan Payments",
    "FOOD_AND_DRINK": "Dining & Coffee",
    "TRANSPORTATION": "Transportation & Gas",
    "TRAVEL": "Travel & Flights",
    "GENERAL_MERCHANDISE": "Shopping & Retail",
    "HOME_IMPROVEMENT": "Shopping & Retail",
    "ENTERTAINMENT": "Entertainment & Media",
    "MEDICAL": "Health & Fitness",
    "PERSONAL_CARE": "Personal Care",
    "TRANSFER_IN": "Transfers & Wires In",
    "TRANSFER_OUT": "Transfers & Wires Out",
    "BANK_FEES": "Debt & Loan Payments",
}


# ---------------------------------------------------------------------------
# Tier-1B: Deterministic Merchant / Description Regex Rules
# ---------------------------------------------------------------------------

MERCHANT_RULES: list[tuple[re.Pattern[str], str]] = [
    # Income
    (
        re.compile(
            r"\b(gusto|adp|paychex|workday|rippling|trinet|payroll|direct\s*dep.*payroll)\b",
            re.IGNORECASE,
        ),
        "Salary & Payroll",
    ),
    (
        re.compile(
            r"\b(upwork|fiverr|stripe\s*payout|consulting\s*fee|freelance)\b",
            re.IGNORECASE,
        ),
        "Freelance & Consulting",
    ),
    (
        re.compile(
            r"\b(dividend|intrst\s*pymnt|interest\s*(paid|payment|pymnt|earned|credit)|"
            r"apy\s*interest|savings\s*interest)\b",
            re.IGNORECASE,
        ),
        "Dividends & Interest",
    ),
    (
        re.compile(
            r"\b(tax\s*refund|reimbursement|cashback\s*redemption|cash\s*back\s*reward)\b",
            re.IGNORECASE,
        ),
        "Refunds & Reimbursements",
    ),
    # Transfers & Credit Card Payments
    (
        re.compile(
            r"\b(credit\s*card\s*payment|chase\s*card\s*serv|amex\s*epayment|"
            r"american\s*express.*payment|citi\s*autopay|capital\s*one.*payment|"
            r"discover.*e-?payment|card\s*autopay|"
            r"automatic\s*payment\s*[-–]?\s*thank|"
            r"(online|mobile)?\s*payment\s*[-–]\s*thank(\s*you)?|"
            r"autopay\s*(payment|thank)|"
            r"applecard\s*gsbank|apple\s*card.*payment|"
            r"citi\s*card.*payment|citicard.*payment|"
            r"barclaycard.*payment|wells\s*fargo.*card.*payment|"
            r"bofa.*credit.*card|synchrony.*payment|"
            r"bilt(?!\s*rent\b).*payment|"
            r"tfr-?to\s*c/c|td\s*visa\s*preauth\s*pymt)\b",
            re.IGNORECASE,
        ),
        "Credit Card Payment",
    ),
    (
        re.compile(
            r"\b(internal\s*transfer|online\s*transfer|ach\s*transfer|"
            r"transfer\s*(to|from)\s*(savings|checking))\b",
            re.IGNORECASE,
        ),
        "Internal Transfer",
    ),
    (
        re.compile(
            r"\b(td\s*mha\s*ppp|td\s*direct\s*inv(esting)?|td\s*easy\s*trade|"
            r"td\s*waterhouse|questrade|wealthsimple\s*(trade|invest))\b",
            re.IGNORECASE,
        ),
        "Brokerage Contribution",
    ),
    # Fixed Expenses
    (
        re.compile(
            r"\b(avalon\s*bay|equity\s*residential|greystar|bilt\s*rent|"
            r"zillow\s*rent|rent\s*payment|mortgage\s*payment|hoa\s*dues)\b",
            re.IGNORECASE,
        ),
        "Housing & Rent",
    ),
    (
        re.compile(
            r"\b(con\s*ed|coned|con\s*edison|pg&e|pge\b|duke\s*energy|comcast|"
            r"xfinity|verizon\s*fios|at&t\s*fiber|spectrum|national\s*grid|"
            r"pacific\s*gas|electric\s*company|water\s*utility)\b",
            re.IGNORECASE,
        ),
        "Utilities & Internet",
    ),
    (
        re.compile(
            r"\b(geico|progressive\s*ins|state\s*farm|allstate|lemonade\s*ins|"
            r"liberty\s*mutual|usaa\s*ins|blue\s*cross|aetna|cigna|unitedhealth)\b",
            re.IGNORECASE,
        ),
        "Insurance",
    ),
    (
        re.compile(
            r"\b(google\s*\*?\s*(google\s*one|one\b|cloud|workspace|storage|domains|gemini)|"
            r"icloud|dropbox|openai|chatgpt|anthropic|claude\.ai|claude\b|cursor\b|windsurf|"
            r"github|gitlab|jetbrains|replit|hugging\s*face|perplexity|midjourney|"
            r"amazon\s*web\s*services|aws\b|microsoft\s*azure|digitalocean|cloudflare|"
            r"vercel|netlify|heroku|supabase|railway\.app|render\.com|fly\.io|ngrok|"
            r"linode|hetzner|backblaze|namecheap|godaddy|porkbun|figma|notion|"
            r"linear\.app|slack\b|zoom\.us|1password|bitwarden|adobe\b|microsoft\s*365|"
            r"datadog|sentry\.io|postman|docker\b|tailscale|twilio|plaid)\b",
            re.IGNORECASE,
        ),
        "Cloud, Dev & AI Tools",
    ),
    (
        re.compile(
            r"\b(netflix|spotify|apple\.com|apple\s*one|hulu|disney\+|"
            r"hbo\s*max|youtube\s*premium|"
            r"new\s*york\s*times|verizon\s*wireless|t-?mobile|at&t\s*wireless|mint\s*mobile)\b",
            re.IGNORECASE,
        ),
        "Phone & Subscriptions",
    ),
    (
        re.compile(
            r"\b(wework|regus|coworking|staples|office\s*depot|officemax|"
            r"fedex\s*office|ups\s*store|kinko'?s|linkedin|o'?reilly\s*media|"
            r"pragmatic\s*prog|manning\s*pub)\b",
            re.IGNORECASE,
        ),
        "Work & Business",
    ),
    (
        re.compile(
            r"\b(bright\s*horizons|daycare|preschool|tuition|coursera|udemy)\b",
            re.IGNORECASE,
        ),
        "Childcare & Education",
    ),
    # Variable Expenses
    (
        re.compile(
            r"\b(whole\s*foods|trader\s*joe'?s?|costco|kroger|safeway|publix|"
            r"wegmans|aldi|sprouts|h-?e-?b|instacart|freshdirect|erewhon|"
            r"albertsons|ralphs|market\s*basket)\b",
            re.IGNORECASE,
        ),
        "Groceries",
    ),
    (
        re.compile(
            r"\b(blue\s*bottle|starbucks|sweetgreen|philz|peet'?s|dunkin|"
            r"chipotle|cava|shake\s*shack|doordash|uber\s*eats|grubhub|"
            r"seamless|panera|chick-?fil-?a|mcdonald'?s|in-?n-?out|sushi|pizzeria)\b",
            re.IGNORECASE,
        ),
        "Dining & Coffee",
    ),
    (
        re.compile(
            r"\b(uber(?!\s*eats)|lyft|waymo|shell\s*oil|shell\b|chevron|exxon|"
            r"mobil|bp\s*oil|arco|texaco|sunoco|mta\s*nyct|bart\b|caltrain|"
            r"amtrak|e-?zpass|fastrak)\b",
            re.IGNORECASE,
        ),
        "Transportation & Gas",
    ),
    (
        re.compile(
            r"\b(delta\s*air|united\s*air|american\s*air|southwest\s*air|"
            r"jetblue|alaska\s*air|airbnb|marriott|hilton|hyatt|expedia|"
            r"booking\.com|hertz|avis|enterprise\s*rent)\b",
            re.IGNORECASE,
        ),
        "Travel & Flights",
    ),
    (
        re.compile(
            r"\b(amazon|amzn|target|walmart|best\s*buy|apple\s*store|nike|"
            r"uniqlo|zara|nordstrom|sephora|ikea|home\s*depot|lowe'?s|etsy|wayfair)\b",
            re.IGNORECASE,
        ),
        "Shopping & Retail",
    ),
    (
        re.compile(
            r"\b(amc\s*theatr|regal\s*cinema|ticketmaster|stubhub|steamgames|"
            r"playstation|nintendo|xbox|audible)\b",
            re.IGNORECASE,
        ),
        "Entertainment & Media",
    ),
    (
        re.compile(
            r"\b(equinox|planet\s*fitness|soulcycle|barry'?s|peloton|classpass|"
            r"orangetheory|ymca|cvs\s*pharmacy|walgreens|rite\s*aid|one\s*medical|"
            r"kaiser\s*permanente|quest\s*diagnostics)\b",
            re.IGNORECASE,
        ),
        "Health & Fitness",
    ),
    (
        re.compile(
            r"\b(ulta\s*beauty|glossier|dry\s*clean|barbershop|hair\s*salon)\b",
            re.IGNORECASE,
        ),
        "Personal Care",
    ),
]


_TRANSFER_DEST_SIGNAL_RE = re.compile(
    r"\b(to:|tfr-?to|transfer\s*to|xfer\s*to|nreg)\b",
    re.IGNORECASE,
)


def _match_merchant_rule(tx: Transaction) -> str | None:
    """Match explicit high-precision brand/merchant regex rules only."""
    text = f"{tx.merchant_name or ''} {tx.raw_description or ''}".strip()
    if not text:
        return None
    for pattern, category_name in MERCHANT_RULES:
        if pattern.search(text):
            return category_name
    return None


def _matches_investment_account_mask(
    tx: Transaction,
    account_type: str,
    investment_masks_by_currency: dict[str, set[str]],
) -> bool:
    """Return True if a depository outflow explicitly targets one of the household's investment account masks."""
    if account_type != AccountType.DEPOSITORY.value or tx.amount >= 0:
        return False
    currency = (tx.currency or "USD").strip().upper()
    masks = investment_masks_by_currency.get(currency)
    if not masks:
        return False
    text = f"{tx.merchant_name or ''} {tx.raw_description or ''}".strip()
    if not text:
        return False
    has_transfer_signal = (
        (tx.plaid_pfc_primary or "").strip().upper() == "TRANSFER_OUT"
        or bool(_TRANSFER_DEST_SIGNAL_RE.search(text))
    )
    if not has_transfer_signal:
        return False
    for mask in masks:
        # Match destination account tokens like "TO: 0001112223334455", "TFR-TO 4455", "NREG 4455", "****4455".
        dest_re = re.compile(
            r"(?:to:\s*|tfr-?to\s+|transfer\s*to\s+|xfer\s*to\s+|"
            r"nreg\s+|acct\s*#?\s*|account\s*#?\s*|\*{2,})\d*"
            + re.escape(mask)
            + r"\b",
            re.IGNORECASE,
        )
        if dest_re.search(text):
            return True
    return False


def _match_tier1(
    tx: Transaction,
    account_type: str = "",
    investment_masks_by_currency: dict[str, set[str]] | None = None,
) -> tuple[str | None, CategorySource | None]:
    """Resolve Tier-1 category name and source via deterministic rules and Plaid PFCv2."""
    # 1. Explicit high-precision brand/merchant rules
    rule_match = _match_merchant_rule(tx)
    if rule_match is not None:
        return rule_match, CategorySource.RULE

    # 1b. Household investment-account mask destination match (e.g. "TO: 0001112223334455" -> mask 4455)
    if investment_masks_by_currency and _matches_investment_account_mask(
        tx, account_type, investment_masks_by_currency
    ):
        return "Brokerage Contribution", CategorySource.RULE

    # 2. Plaid PFCv2 detailed code, then primary code
    if tx.plaid_pfc_detailed:
        key = tx.plaid_pfc_detailed.strip().upper()
        if key in PLAID_PFC_TO_CATEGORY:
            return PLAID_PFC_TO_CATEGORY[key], CategorySource.PLAID

    if tx.plaid_pfc_primary:
        key = tx.plaid_pfc_primary.strip().upper()
        if key in PLAID_PFC_TO_CATEGORY:
            return PLAID_PFC_TO_CATEGORY[key], CategorySource.PLAID

    return None, None


def _derive_cash_flow_type(tx: Transaction, category: Category) -> str:
    """Compute canonical cash_flow_type from category group_type, transfer status, and sign."""
    if tx.transfer_pair_id is not None or category.group_type == CategoryGroupType.TRANSFER.value:
        return CashFlowType.TRANSFER.value
    if category.group_type == CategoryGroupType.SAVINGS.value and tx.amount < 0:
        return CashFlowType.INVESTMENT.value
    if category.group_type == CategoryGroupType.INCOME.value:
        return CashFlowType.INCOME.value
    if tx.amount > 0:
        return CashFlowType.INCOME.value
    return CashFlowType.EXPENSE.value


async def _call_tier2_llm_batch(
    batch: list[Transaction],
    allowed_category_names: list[str],
) -> dict[str, str]:
    """Optionally classify uncategorized transactions via ZDR LLM endpoint after PII scrubbing.

    Returns mapping of `{str(tx.id): category_name}`. Cleanly returns `{}` if disabled or on error.
    """
    if settings.llm_provider == "none" or not settings.llm_api_key or not batch:
        return {}

    sanitized_items = [
        {
            "id": str(tx.id),
            "merchant": scrub_pii(tx.merchant_name or ""),
            "description": scrub_pii(tx.raw_description or ""),
            "amount_direction": "inflow" if tx.amount > 0 else "outflow",
            "plaid_pfc": tx.plaid_pfc_detailed or tx.plaid_pfc_primary or "",
        }
        for tx in batch
    ]

    system_prompt = (
        "You are a financial transaction categorizer. For each transaction item, pick the "
        "single best category from the provided allowed_categories list. "
        "Return strict JSON with a single object mapping transaction id to category name."
    )
    user_payload = json.dumps(
        {
            "allowed_categories": allowed_category_names,
            "transactions": sanitized_items,
        }
    )

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            if settings.llm_provider == "openai":
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {settings.llm_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": "gpt-4o-mini",
                        "temperature": 0,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_payload},
                        ],
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
            elif settings.llm_provider == "gemini":
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"gemini-2.0-flash:generateContent?key={settings.llm_api_key}"
                )
                resp = await client.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [{"text": f"{system_prompt}\n\n{user_payload}"}],
                            }
                        ],
                        "generationConfig": {
                            "temperature": 0,
                            "responseMimeType": "application/json",
                        },
                    },
                )
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(text)
            else:
                return {}
    except Exception as exc:  # noqa: BLE001 - external LLM fallback must never crash ingestion
        logger.warning("Tier-2 LLM categorization skipped due to error: %s", exc)
        return {}

    if not isinstance(parsed, dict):
        return {}

    allowed_set = set(allowed_category_names)
    return {
        str(tx_id): str(cat_name)
        for tx_id, cat_name in parsed.items()
        if isinstance(cat_name, str) and cat_name in allowed_set
    }


async def categorize_household_transactions(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> int:
    """Categorize uncategorized non-deleted transactions in a household.

    Strictly NEVER overwrites `user_category_id` or mutates `category_source` / `cash_flow_type`
    when `category_source == CategorySource.USER`.
    """
    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    categories = list(cat_result.scalars().all())
    existing_system_names = {c.name for c in categories if c.household_id is None}
    required_system_names = {spec.name for spec in SYSTEM_CATEGORIES}
    if not required_system_names.issubset(existing_system_names):
        await seed_system_categories(db)
        cat_result = await db.execute(
            select(Category).where(
                or_(
                    Category.household_id.is_(None),
                    Category.household_id == household_id,
                )
            )
        )
        categories = list(cat_result.scalars().all())

    # Prefer household-custom category when names match, otherwise system default.
    cat_by_name: dict[str, Category] = {}
    for cat in categories:
        if cat.household_id is None and cat.name not in cat_by_name:
            cat_by_name[cat.name] = cat
    for cat in categories:
        if cat.household_id == household_id:
            cat_by_name[cat.name] = cat

    uncategorized_cat = cat_by_name.get("Uncategorized")
    uncategorized_id = uncategorized_cat.id if uncategorized_cat else None

    # Collect unique 4+ digit numeric masks of household INVESTMENT accounts per currency
    # so depository outflows targeting a linked brokerage (e.g. "TO: 0001112223334455" -> mask 4455)
    # are automatically classified as Brokerage Contribution.
    acc_result = await db.execute(
        select(Account.type, Account.mask, Account.currency).where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
        )
    )
    raw_inv_masks: dict[str, set[str]] = {}
    non_inv_masks: dict[str, set[str]] = {}
    for acc_type, acc_mask, acc_currency in acc_result.all():
        clean_mask = (acc_mask or "").strip()
        if len(clean_mask) < 4 or not clean_mask.isdigit():
            continue
        cur = (acc_currency or "USD").strip().upper()
        if acc_type == AccountType.INVESTMENT.value:
            raw_inv_masks.setdefault(cur, set()).add(clean_mask)
        else:
            non_inv_masks.setdefault(cur, set()).add(clean_mask)
    investment_masks_by_currency: dict[str, set[str]] = {
        cur: masks - non_inv_masks.get(cur, set())
        for cur, masks in raw_inv_masks.items()
        if masks - non_inv_masks.get(cur, set())
    }

    # Load all non-deleted transactions belonging to household_id along with their parent Account.type.
    # Uncategorized/None rows go through full Tier-1 + Tier-2 classification; already auto-categorized
    # non-USER rows are checked against explicit MERCHANT_RULES and investment-account masks so newly
    # added rules (e.g. Google One -> Cloud, Dev & AI Tools, TD MHA PPP -> Brokerage Contribution)
    # automatically upgrade stale Plaid/rule assignments on re-enrichment.
    tx_query = (
        select(Transaction, Account.type)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Transaction.deleted_at.is_(None),
        )
    )

    tx_result = await db.execute(tx_query)
    tx_rows = list(tx_result.all())
    if not tx_rows:
        return 0

    categorized_count = 0
    remaining_for_llm: list[Transaction] = []

    def _apply_category(
        tx: Transaction,
        account_type: str,
        cat: Category,
        matched_source: CategorySource,
    ) -> bool:
        """Apply resolved category with credit card payoff & refund guards; return True if changed."""
        if (
            account_type == AccountType.CREDIT.value
            and (
                (tx.plaid_pfc_primary or "").upper() == "LOAN_PAYMENTS"
                or cat.name == "Debt & Loan Payments"
            )
            and "Credit Card Payment" in cat_by_name
        ):
            target_cat = cat_by_name["Credit Card Payment"]
            target_source = CategorySource.RULE.value
            target_cft = CashFlowType.TRANSFER.value
        elif (
            tx.amount > 0
            and cat.name == "Brokerage Contribution"
            and "Transfers & Wires In" in cat_by_name
        ):
            target_cat = cat_by_name["Transfers & Wires In"]
            target_source = matched_source.value
            target_cft = CashFlowType.INCOME.value
        elif (
            tx.amount > 0
            and cat.name == "Transfers & Wires Out"
            and "Transfers & Wires In" in cat_by_name
        ):
            target_cat = cat_by_name["Transfers & Wires In"]
            target_source = matched_source.value
            target_cft = CashFlowType.INCOME.value
        elif (
            tx.amount < 0
            and cat.name == "Transfers & Wires In"
            and "Transfers & Wires Out" in cat_by_name
        ):
            target_cat = cat_by_name["Transfers & Wires Out"]
            target_source = matched_source.value
            target_cft = CashFlowType.EXPENSE.value
        elif (
            tx.amount > 0
            and cat.group_type
            in (CategoryGroupType.FIXED.value, CategoryGroupType.VARIABLE.value)
            and "Refunds & Reimbursements" in cat_by_name
        ):
            target_cat = cat_by_name["Refunds & Reimbursements"]
            target_source = CategorySource.RULE.value
            target_cft = CashFlowType.INCOME.value
            existing_meta = (
                dict(tx.ai_enrichment) if isinstance(tx.ai_enrichment, dict) else {}
            )
            existing_meta["refund_for_category"] = cat.name
            tx.ai_enrichment = existing_meta
        else:
            target_cat = cat
            target_source = matched_source.value
            target_cft = _derive_cash_flow_type(tx, cat)

        changed = (
            tx.auto_category_id != target_cat.id
            or tx.category_source != target_source
            or tx.cash_flow_type != target_cft
        )
        tx.auto_category_id = target_cat.id
        tx.category_source = target_source
        tx.cash_flow_type = target_cft
        return changed

    for tx, account_type in tx_rows:
        # Strictly preserve manual user overrides.
        is_user_overridden = (
            tx.category_source == CategorySource.USER.value
            or tx.user_category_id is not None
        )
        if is_user_overridden:
            continue

        # Already paired as transfer: ensure it stays classified as TRANSFER.
        if tx.transfer_pair_id is not None:
            if tx.auto_category_id is None:
                transfer_cat = cat_by_name.get("Internal Transfer")
                if transfer_cat is not None:
                    tx.auto_category_id = transfer_cat.id
                    tx.category_source = CategorySource.RULE.value
                    tx.cash_flow_type = CashFlowType.TRANSFER.value
                    categorized_count += 1
            continue

        # Re-evaluate stale unpaired transfer/other-income auto-categorizations so wires,
        # brokerage contributions, and Canadian salary PFC codes upgrade cleanly on enrichment.
        re_eval_cat_ids = {
            c.id
            for name in ("Internal Transfer", "Investment Transfer", "Other Income")
            if (c := cat_by_name.get(name)) is not None
        }
        needs_full_classification = (
            tx.auto_category_id is None
            or (uncategorized_id is not None and tx.auto_category_id == uncategorized_id)
            or tx.auto_category_id in re_eval_cat_ids
        )

        if needs_full_classification:
            matched_name, matched_source = _match_tier1(
                tx,
                account_type=account_type,
                investment_masks_by_currency=investment_masks_by_currency,
            )
            if matched_name and matched_name in cat_by_name and matched_source is not None:
                cat = cat_by_name[matched_name]
                if _apply_category(tx, account_type, cat, matched_source):
                    categorized_count += 1
            elif tx.auto_category_id is None or (
                uncategorized_id is not None and tx.auto_category_id == uncategorized_id
            ):
                remaining_for_llm.append(tx)
        else:
            # Upgrade stale non-USER auto-categorizations if an explicit merchant rule
            # or household investment-account mask rule now matches.
            rule_name = _match_merchant_rule(tx)
            if rule_name is None and _matches_investment_account_mask(
                tx, account_type, investment_masks_by_currency
            ):
                rule_name = "Brokerage Contribution"
            if rule_name and rule_name in cat_by_name:
                cat = cat_by_name[rule_name]
                if tx.auto_category_id != cat.id:
                    if _apply_category(tx, account_type, cat, CategorySource.RULE):
                        categorized_count += 1

    # Tier-2 optional ZDR LLM fallback on remaining uncategorized transactions.
    if remaining_for_llm and settings.llm_provider != "none" and settings.llm_api_key:
        allowed_names = sorted(cat_by_name.keys())
        batch_size = 25
        still_unmatched: list[Transaction] = []
        for idx in range(0, len(remaining_for_llm), batch_size):
            batch = remaining_for_llm[idx : idx + batch_size]
            llm_results = await _call_tier2_llm_batch(batch, allowed_names)
            for tx in batch:
                suggested_name = llm_results.get(str(tx.id))
                if suggested_name and suggested_name in cat_by_name and suggested_name != "Uncategorized":
                    cat = cat_by_name[suggested_name]
                    tx.auto_category_id = cat.id
                    tx.category_source = CategorySource.AI.value
                    tx.cash_flow_type = _derive_cash_flow_type(tx, cat)
                    tx.ai_enrichment = {
                        "provider": settings.llm_provider,
                        "scrubbed_description": scrub_pii(tx.raw_description or ""),
                        "suggested_category": suggested_name,
                    }
                    categorized_count += 1
                else:
                    still_unmatched.append(tx)
        remaining_for_llm = still_unmatched

    # Assign Uncategorized fallback (only when auto_category_id was None).
    if uncategorized_cat is not None:
        for tx in remaining_for_llm:
            if tx.auto_category_id is None:
                tx.auto_category_id = uncategorized_cat.id
                tx.category_source = CategorySource.RULE.value
                tx.cash_flow_type = (
                    CashFlowType.INCOME.value
                    if tx.amount > 0
                    else CashFlowType.EXPENSE.value
                )

    await db.flush()
    return categorized_count
