"""
Does the money that the gateway pays out match what customers paid, and does it reach the bank?

Three books are compared, to the paisa: ours, the settlement report of the gateway, and the credit
in the bank account. Every row of the report gets a verdict. Nothing is rounded away: whatever does
not fit is an incident, and the amount stays visible in an account until somebody explains it.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invarpay import audit, ledger, money
from invarpay.clock import new_id, now
from invarpay.desk import Desk
from invarpay.errors import Conflict, GatewayError, InvarPayError, NotFound
from invarpay.models import Merchant, Order, Payment, Refund, Settlement, SettlementRow
from invarpay.states import Status

NEEDED = ("entity_id", "type", "amount", "credit", "debit", "settlement_id")
MAX_ROWS = 50_000


def read_report(text: str) -> list[dict[str, Any]]:
    """
    Read a settlement report: the JSON of Razorpay's recon API (amounts in paise), or the CSV from
    its dashboard (amounts in rupees). A row that cannot be read stops the import, with its number.
    """
    text = text.lstrip("\ufeff").strip()
    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError as error:
            raise InvarPayError(f"This is not valid JSON: {error}") from error
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise InvarPayError("The JSON has no list of items")
        return [_clean(item, number, paise=True) for number, item in enumerate(items, start=1)]
    reader = csv.DictReader(io.StringIO(text))
    names = {(name or "").strip().lower() for name in reader.fieldnames or []}
    missing = [name for name in NEEDED if name not in names]
    if missing:
        raise InvarPayError(f"These columns are missing: {', '.join(missing)}")
    rows = []
    for number, row in enumerate(reader, start=2):
        values = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        rows.append(_clean(values, number, paise=False))
        if len(rows) > MAX_ROWS:
            raise InvarPayError(f"More than {MAX_ROWS} rows. Import one month at a time")
    return rows


def _clean(item: Any, number: int, *, paise: bool) -> dict[str, Any]:
    if not isinstance(item, dict) or any(name not in item for name in NEEDED):
        raise InvarPayError(f"Row {number} is not a row of a settlement report")
    currency = str(item.get("currency") or "INR").upper()

    def amount(name: str) -> int:
        value = item.get(name) or 0
        if paise:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} is not a whole number")
            return value
        return money.parse(str(value), currency)

    try:
        return {
            "entity_id": str(item["entity_id"]).strip(),
            "kind": str(item["type"]).strip().lower(),
            "amount": amount("amount"),
            "debit": amount("debit"),
            "credit": amount("credit"),
            "fee": amount("fee"),
            "tax": amount("tax"),
            "currency": currency,
            "settlement_id": str(item["settlement_id"]).strip(),
            "utr": str(item.get("settlement_utr") or "").strip(),
            "payment_id": str(item.get("payment_id") or "").strip(),
            "order_id": str(item.get("order_id") or "").strip(),
        }
    except ValueError as error:
        raise InvarPayError(f"Row {number}: {error}") from error


class Settlements:
    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.db = desk.db
        self.merchant_id = desk.merchant_id

    def load(self, rows: list[dict[str, Any]], actor: str) -> dict[str, Any]:
        """Import a report. Importing the same report again changes nothing."""
        self._catch_up(rows)
        batches: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            if not row["settlement_id"] or not row["entity_id"]:
                raise InvarPayError("A row has no settlement_id or no entity_id")
            batches[row["settlement_id"]].append(row)
        verdicts: dict[str, int] = defaultdict(int)
        new = 0
        with self.desk.tx() as session:
            merchant = session.get_one(Merchant, self.merchant_id)
            for gateway_id, batch in batches.items():
                settlement = session.scalar(
                    select(Settlement).where(
                        Settlement.merchant_id == self.merchant_id,
                        Settlement.gateway_settlement_id == gateway_id,
                    )
                )
                if settlement is None:
                    settlement = Settlement(
                        id=new_id("set"),
                        merchant_id=self.merchant_id,
                        gateway_settlement_id=gateway_id,
                        currency=batch[0]["currency"],
                        net=0,
                        fee=0,
                        tax=0,
                    )
                    session.add(settlement)
                    session.flush()
                settlement.utr = settlement.utr or batch[0]["utr"]
                known = set(
                    session.scalars(
                        select(SettlementRow.entity_id).where(
                            SettlementRow.settlement_id == settlement.id
                        )
                    )
                )
                for row in batch:
                    if row["entity_id"] in known:
                        continue
                    if settlement.bank_amount is not None:
                        raise Conflict(
                            f"Settlement {gateway_id} is closed: its money is in the bank already"
                        )
                    known.add(row["entity_id"])
                    verdicts[self._row(session, merchant, settlement, row)] += 1
                    new += 1
                self._too_expensive(session, merchant, settlement)
            audit.record(
                session,
                self.merchant_id,
                actor,
                "settlement.imported",
                settlements=sorted(batches),
                rows=len(rows),
                new_rows=new,
                verdicts=dict(verdicts),
            )
        return {
            "settlements": len(batches),
            "rows": len(rows),
            "new_rows": new,
            "verdicts": dict(verdicts),
            "problems": sum(n for verdict, n in verdicts.items() if verdict != "fits"),
        }

    def fetch(self, year: int, month: int, day: int | None, actor: str) -> dict[str, Any]:
        """Get the report from the gateway instead of from a file."""
        rows = self.desk.gateway.settlement_rows(year, month, day)
        return self.load([_clean(r, n, paise=True) for n, r in enumerate(rows, start=1)], actor)

    def _catch_up(self, rows: list[dict[str, Any]]) -> None:
        """
        A payment in the report that we do not call captured means that we missed something. Ask
        the gateway, instead of believing a file.
        """
        wanted = {r["entity_id"] for r in rows if r["kind"] == "payment"}
        orders = {r["order_id"] for r in rows if r["order_id"]}
        with self.db.read() as session:
            captured = set(
                session.scalars(
                    select(Payment.gateway_payment_id).where(
                        Payment.merchant_id == self.merchant_id,
                        Payment.status == Status.CAPTURED.value,
                    )
                )
            )
            behind = {r["order_id"] for r in rows if r["entity_id"] in wanted - captured}
            ids = session.scalars(
                select(Order.id).where(
                    Order.merchant_id == self.merchant_id,
                    Order.gateway_order_id.in_(behind & orders),
                )
            ).all()
        for order_id in ids:
            try:
                self.desk.check(order_id, "settlement import")
            except GatewayError:
                pass  # the row gets the verdict that we could not confirm it

    def _row(
        self, session: Session, merchant: Merchant, settlement: Settlement, row: dict[str, Any]
    ) -> str:
        """Compare one row, book it, and say what is wrong with it."""
        amount, debit, credit = row["amount"], row["debit"], row["credit"]
        fee, tax = row["fee"], row["tax"]
        # In the API the fee includes the tax, in the dashboard it does not. The numbers tell.
        if credit and credit == amount - fee:
            fee -= tax
        verdict, why, payment = "fits", "", None
        lines: list[tuple[str, int, int]] = []

        if row["kind"] == "payment":
            payment = session.scalar(
                select(Payment).where(
                    Payment.merchant_id == self.merchant_id,
                    Payment.gateway_payment_id == row["entity_id"],
                )
            )
            before = session.scalar(
                select(Settlement.gateway_settlement_id)
                .join(SettlementRow, SettlementRow.settlement_id == Settlement.id)
                .where(
                    SettlementRow.merchant_id == self.merchant_id,
                    SettlementRow.entity_id == row["entity_id"],
                )
            )
            agreed_fee = money.share(amount, merchant.fee_bps)
            agreed = agreed_fee + money.share(agreed_fee, merchant.tax_bps)
            ours = ledger.GATEWAY
            expected = amount
            if credit != amount - fee - tax or debit:
                verdict = "does not add up"
                why = (
                    f"{money.show(amount)} minus fee and tax is {money.show(amount - fee - tax)}, "
                    f"but the row says {money.show(credit)}"
                )
            elif payment is None or payment.state is not Status.CAPTURED:
                verdict, ours = "unknown payment", ledger.UNEXPLAINED
                why = "The gateway pays out a payment that InvarPay does not know as captured"
            elif before:
                verdict, ours = "paid out twice", ledger.UNEXPLAINED
                why = f"This payment was in settlement {before} already"
            elif amount != payment.amount:
                verdict, expected = "wrong amount", payment.amount
                why = f"The customer paid {money.show(payment.amount, payment.currency)}"
            elif fee + tax > agreed + 1:  # one paisa for a different way of rounding
                verdict = "fee too high"
                why = (
                    f"{money.show(fee + tax)} were kept, {money.show(agreed)} are agreed. "
                    f"That is {money.show(fee + tax - agreed)} too much"
                )
            lines = [
                ledger.side(ledger.TRANSIT, credit - debit),
                ledger.side(ledger.FEES, fee),
                ledger.side(ledger.TAX, tax),
                ledger.side(ours, -expected),
            ]
        elif row["kind"] == "refund":
            refund = session.scalar(
                select(Refund).where(
                    Refund.merchant_id == self.merchant_id,
                    Refund.gateway_refund_id == row["entity_id"],
                )
            )
            payment = session.get(Payment, refund.payment_id) if refund else None
            if refund is None:
                verdict, why = "unknown refund", "InvarPay does not know this refund"
            elif debit != refund.amount:
                verdict = "wrong amount"
                why = f"The refund was {money.show(refund.amount, refund.currency)}"
            lines = [
                ledger.side(ledger.GATEWAY if refund else ledger.UNEXPLAINED, debit),
                ledger.side(ledger.TRANSIT, credit - debit),
            ]
        else:
            verdict, why = "adjustment", f"The gateway calls it “{row['kind']}”"
            lines = [
                ledger.side(ledger.TRANSIT, credit - debit),
                ledger.side(ledger.ADJUSTMENTS, debit - credit),
            ]

        # What does not add up is money without an explanation, and has its own account
        rest = sum(d for _, d, _ in lines) - sum(c for _, _, c in lines)
        if rest:
            lines.append(ledger.side(ledger.UNEXPLAINED, -rest))
        if any(d or c for _, d, c in lines):
            ledger.post(
                session,
                self.merchant_id,
                f"settlement:{settlement.gateway_settlement_id}:{row['entity_id']}",
                f"Settlement of {row['entity_id']}",
                row["currency"],
                lines,
                order_id=payment.order_id if payment else None,
            )
        settlement.net += credit - debit
        settlement.fee += fee
        settlement.tax += tax
        session.add(
            SettlementRow(
                merchant_id=self.merchant_id,
                settlement_id=settlement.id,
                entity_id=row["entity_id"],
                kind=row["kind"],
                amount=amount,
                debit=debit,
                credit=credit,
                fee=fee,
                tax=tax,
                payment_id=payment.id if payment else None,
                verdict=verdict,
                why=why,
            )
        )
        session.flush()
        if verdict not in ("fits", "adjustment", "fee too high"):
            self.desk._incident(
                session,
                "settlement-" + verdict.replace(" ", "-"),
                payment,
                f"{row['entity_id']} in settlement {settlement.gateway_settlement_id}: {why}.",
                about=f"{settlement.gateway_settlement_id}:{row['entity_id']}"[:80],
                amount=amount,
                currency=row["currency"],
            )
        return verdict

    def _too_expensive(self, session: Session, merchant: Merchant, settlement: Settlement) -> None:
        """One incident for all fees of a settlement, with the total that can be claimed back."""
        rows = session.scalars(
            select(SettlementRow).where(
                SettlementRow.settlement_id == settlement.id,
                SettlementRow.verdict == "fee too high",
            )
        ).all()
        if not rows:
            return
        agreed = 0
        for row in rows:
            fee = money.share(row.amount, merchant.fee_bps)
            agreed += fee + money.share(fee, merchant.tax_bps)
        extra = sum(row.fee + row.tax for row in rows) - agreed
        self.desk._incident(
            session,
            "settlement-fee-too-high",
            None,
            f"The gateway kept {money.show(extra, settlement.currency)} more than agreed in "
            f"settlement {settlement.gateway_settlement_id}, in {len(rows)} "
            f"payment{'s' if len(rows) > 1 else ''}. It can be claimed back.",
            about=settlement.gateway_settlement_id,
            amount=extra,
            currency=settlement.currency,
        )

    def bank_credit(self, utr: str, amount: int, actor: str) -> dict[str, Any]:
        """The bank account shows a credit with this reference number. Does the amount fit?"""
        if amount <= 0:
            raise InvarPayError("The amount has to be more than zero")
        with self.desk.tx() as session:
            settlement = session.scalar(
                select(Settlement).where(
                    Settlement.merchant_id == self.merchant_id, Settlement.utr == utr.strip()
                )
            )
            if settlement is None or not utr.strip():
                raise NotFound(
                    "No settlement has this reference number. Import the settlement report first"
                )
            if settlement.bank_amount is not None:
                raise Conflict("This settlement was confirmed already")
            settlement.bank_amount, settlement.bank_at = amount, now()
            missing = settlement.net - amount
            ledger.post(
                session,
                self.merchant_id,
                f"bank:{settlement.gateway_settlement_id}",
                f"Bank credit {settlement.utr}",
                settlement.currency,
                [(ledger.BANK, amount, 0), (ledger.TRANSIT, 0, amount)],
            )
            audit.record(
                session,
                self.merchant_id,
                actor,
                "bank.confirmed",
                settlement=settlement.gateway_settlement_id,
                utr=settlement.utr,
                amount=amount,
                expected=settlement.net,
            )
            if missing:
                word = "less" if missing > 0 else "more"
                self.desk._incident(
                    session,
                    "bank-difference",
                    None,
                    f"The bank got {money.show(amount, settlement.currency)} for {settlement.utr}. "
                    f"That is {money.show(abs(missing), settlement.currency)} {word} than the "
                    "settlement report says.",
                    about=settlement.gateway_settlement_id,
                    amount=abs(missing),
                    currency=settlement.currency,
                )
            return {
                "settlement_id": settlement.gateway_settlement_id,
                "expected": settlement.net,
                "arrived": amount,
                "missing": missing,
                "fits": missing == 0,
            }

    def money_map(self, currency: str = "INR") -> dict[str, Any]:
        """Where is the money right now, and which of it is late?"""
        with self.db.read() as session:
            merchant = session.get_one(Merchant, self.merchant_id)
            values = ledger.balances(session, self.merchant_id, currency)
            paid_out = select(SettlementRow.payment_id).where(
                SettlementRow.merchant_id == self.merchant_id,
                SettlementRow.kind == "payment",
                SettlementRow.payment_id.is_not(None),
            )
            waiting = session.scalars(
                select(Payment)
                .where(
                    Payment.merchant_id == self.merchant_id,
                    Payment.status == Status.CAPTURED.value,
                    Payment.currency == currency,
                    Payment.id.not_in(paid_out),
                )
                .order_by(Payment.captured_at)
            ).all()
            uncertain = session.scalar(
                select(func.coalesce(func.sum(Payment.amount), 0)).where(
                    Payment.merchant_id == self.merchant_id,
                    Payment.currency == currency,
                    Payment.status.in_((Status.UNKNOWN.value, Status.PENDING.value)),
                )
            )
        late = []
        for payment in waiting:
            due = due_date(payment.captured_at or payment.created_at, merchant.settlement_days)
            if due < now():
                late.append(
                    {
                        "payment_id": payment.id,
                        "gateway_payment_id": payment.gateway_payment_id,
                        "amount": payment.amount - payment.refunded,
                        "due_at": due.isoformat(),
                        "days_late": (now() - due).days + 1,
                    }
                )
        return {
            "currency": currency,
            "sold": -values[ledger.SALES],
            "refunded": values[ledger.REFUNDS],
            "at_gateway": values[ledger.GATEWAY],
            "on_its_way": values[ledger.TRANSIT],
            "in_bank": values[ledger.BANK],
            "fees": values[ledger.FEES],
            "tax_to_claim": values[ledger.TAX],
            "adjustments": values[ledger.ADJUSTMENTS],
            "owed_to_customers": -values[ledger.OWED],
            "unexplained": -values[ledger.UNEXPLAINED],
            "uncertain": int(uncertain or 0),
            "late": late,
            "late_amount": sum(row["amount"] for row in late),
        }


def due_date(captured: datetime, working_days: int) -> datetime:
    """When the gateway has to pay out: so many working days later. Weekends do not count."""
    day = captured
    while working_days > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            working_days -= 1
    return day + timedelta(days=1)


def compare_files(
    ours: str, report: str, fee_bps: int = 200, tax_bps: int = 1800
) -> dict[str, Any]:
    """The same comparison without a database: your list of payments against a report."""
    reader = csv.DictReader(io.StringIO(ours.strip()))
    names = [(name or "").strip().lower() for name in reader.fieldnames or []]
    if "payment_id" not in names or "amount" not in names:
        raise InvarPayError("Your list needs the columns payment_id and amount")
    known: dict[str, int] = {}
    for number, row in enumerate(reader, start=2):
        values = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        try:
            known[values["payment_id"]] = money.parse(values["amount"])
        except ValueError as error:
            raise InvarPayError(f"Row {number} of your list: {error}") from error
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    net = 0
    for item in read_report(report):
        name, amount = item["entity_id"], item["amount"]
        net += item["credit"] - item["debit"]
        if item["kind"] != "payment":
            continue
        kept = amount - item["credit"]
        fee = money.share(amount, fee_bps)
        agreed = fee + money.share(fee, tax_bps)
        verdict, why = "fits", ""
        if name not in known:
            verdict, why = "unknown payment", f"{money.show(amount)} that your list does not have"
        elif name in seen:
            verdict, why = "paid out twice", "It is in the report more than once"
        elif known[name] != amount:
            verdict = "wrong amount"
            why = f"{money.show(amount)} in the report, {money.show(known[name])} in your list"
        elif kept > agreed + 1:
            verdict = "fee too high"
            why = f"{money.show(kept)} were kept, {money.show(agreed)} are agreed"
        seen.add(name)
        rows.append({"id": name, "amount": amount, "verdict": verdict, "why": why})
    for name, amount in known.items():
        if name not in seen:
            rows.append(
                {
                    "id": name,
                    "amount": amount,
                    "verdict": "missing",
                    "why": f"{money.show(amount)} were not paid out",
                }
            )
    fits = sum(row["verdict"] == "fits" for row in rows)
    return {"rows": rows, "fits": fits, "problems": len(rows) - fits, "net": net}
