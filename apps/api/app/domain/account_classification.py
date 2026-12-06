"""Shared account classification helpers (e.g., Certificates of Deposit / Term Deposits)."""

from __future__ import annotations

import re

from app.models.account import Account

_CD_SUBTYPES = frozenset(
    {
        "cd",
        "gic",
        "term deposit",
        "term_deposit",
        "time deposit",
        "time_deposit",
    }
)

_CD_NAME_RE = re.compile(
    r"\b(certificate\s+of\s+deposit|term\s+deposit|time\s+deposit|"
    r"guaranteed\s+investment\s+cert(ificate)?|\bgic\b|\bcd\b)\b",
    re.IGNORECASE,
)


def is_cd_account(acc: Account) -> bool:
    """Return True when an account is a Certificate of Deposit (CD), GIC, or fixed-term deposit.

    Many institutions (e.g., Citibank Online via Plaid) report CDs as DEPOSITORY / savings
    rather than INVESTMENT; detecting them explicitly ensures they appear in the Investments
    portfolio under CDs & Term Deposits and are excluded from liquid cash runway.
    """
    sub = (acc.subtype or "").strip().lower()
    if sub in _CD_SUBTYPES:
        return True
    for raw_label in (acc.name, acc.official_name):
        label = (raw_label or "").strip()
        if label and _CD_NAME_RE.search(label):
            return True
    return False
