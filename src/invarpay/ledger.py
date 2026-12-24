"""
The merchant's own books, in double entry.

    capture      debit 1020 Gateway          credit 4010 Sales
    refund       debit 4020 Refunds          credit 1020 Gateway
    settlement   debit 1030 On its way       credit 1020 Gateway
                 debit 5010 Fees, 1040 GST
    bank         debit 1010 Bank             credit 1030 On its way

Money that should not be there gets an account of its own instead of being called a sale: 2020 for
what belongs to a customer who paid twice, 2090 for what nobody can explain yet.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invarpay.clock import new_id, now
from invarpay.errors import Unbalanced
from invarpay.models import Entry, Line


class Account(NamedTuple):
    code: str
    name: str
    kind: str  # asset, liability, income or expense
    meaning: str


BANK = "1010"
GATEWAY = "1020"
TRANSIT = "1030"
TAX = "1040"
OWED = "2020"
UNEXPLAINED = "2090"
SALES = "4010"
REFUNDS = "4020"
FEES = "5010"
ADJUSTMENTS = "5090"

ACCOUNTS = {
    account.code: account
    for account in (
        Account(BANK, "Bank account", "asset", "Money that arrived"),
        Account(GATEWAY, "Held by the gateway", "asset", "Captured, not paid out yet"),
        Account(TRANSIT, "On its way to the bank", "asset", "Paid out, not seen in the bank yet"),
        Account(TAX, "GST on fees", "asset", "Tax paid on gateway fees, which can be claimed back"),
        Account(OWED, "Owed to customers", "liability", "Paid twice, has to go back"),
        Account(UNEXPLAINED, "Unexplained money", "liability", "Arrived, and nobody knows why yet"),
        Account(SALES, "Sales", "income", "What customers paid for"),
        Account(REFUNDS, "Refunds", "income", "What customers got back"),
        Account(FEES, "Gateway fees", "expense", "What the gateway kept"),
        Account(ADJUSTMENTS, "Gateway adjustments", "expense", "Corrections by the gateway"),
    )
}


def post(
    session: Session,
    merchant_id: str,
    source: str,
    text: str,
    currency: str,
    lines: Iterable[tuple[str, int, int]],
    order_id: str | None = None,
) -> Entry | None:
    """
    Write one entry of (account, debit, credit). Returns None if this source was booked before.

    An entry whose sides differ is refused here, before anything is written.
    """
    rows = [(account, debit, credit) for account, debit, credit in lines if debit or credit]
    debits = sum(debit for _, debit, _ in rows)
    credits = sum(credit for _, _, credit in rows)
    if debits != credits or not rows or any(account not in ACCOUNTS for account, _, _ in rows):
        raise Unbalanced(f"{source}: debits are {debits}, credits are {credits}")
    exists = select(Entry.id).where(Entry.merchant_id == merchant_id, Entry.source == source)
    if session.scalar(exists):
        return None
    entry = Entry(
        id=new_id("je"),
        merchant_id=merchant_id,
        source=source,
        text=text,
        currency=currency,
        order_id=order_id,
        at=now(),
        lines=[
            Line(account=account, debit=debit, credit=credit) for account, debit, credit in rows
        ],
    )
    session.add(entry)
    session.flush()
    return entry


def side(account: str, amount: int) -> tuple[str, int, int]:
    """A line that adds an amount on the debit side, or on the credit side if it is negative."""
    return (account, amount, 0) if amount >= 0 else (account, 0, -amount)


def balances(session: Session, merchant_id: str, currency: str = "INR") -> dict[str, int]:
    """Debits minus credits for every account."""
    rows = session.execute(
        select(Line.account, func.sum(Line.debit) - func.sum(Line.credit))
        .join(Entry, Entry.id == Line.entry_id)
        .where(Entry.merchant_id == merchant_id, Entry.currency == currency)
        .group_by(Line.account)
    )
    found = {account: int(value or 0) for account, value in rows}
    return {code: found.get(code, 0) for code in ACCOUNTS}


def statement(session: Session, merchant_id: str, currency: str = "INR") -> dict[str, Any]:
    """
    The trial balance, added up from the lines, and the entries that do not balance.

    Nothing can write such an entry through this module. It is looked for anyway, because somebody
    may have changed the database.
    """
    values = balances(session, merchant_id, currency)
    broken = session.execute(
        select(Entry.id, func.sum(Line.debit), func.sum(Line.credit))
        .join(Line, Line.entry_id == Entry.id)
        .where(Entry.merchant_id == merchant_id, Entry.currency == currency)
        .group_by(Entry.id)
        .having(func.sum(Line.debit) != func.sum(Line.credit))
    ).all()
    debits = sum(value for value in values.values() if value > 0)
    credits = -sum(value for value in values.values() if value < 0)
    return {
        "currency": currency,
        "accounts": [
            {
                "code": code,
                "name": ACCOUNTS[code].name,
                "kind": ACCOUNTS[code].kind,
                "meaning": ACCOUNTS[code].meaning,
                "debit": max(value, 0),
                "credit": max(-value, 0),
            }
            for code, value in values.items()
        ],
        "debits": debits,
        "credits": credits,
        "balanced": debits == credits and not broken,
        "broken_entries": [row[0] for row in broken],
    }
