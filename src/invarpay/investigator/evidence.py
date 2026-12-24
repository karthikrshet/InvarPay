"""Collect what is known about a payment. Every piece gets a number that a report has to name."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from invarpay import ledger, money
from invarpay.models import AuditEvent, Incident, Payment, Refund, SettlementRow
from invarpay.states import Status

MEANING = {
    Status.INITIATED: "was started, and the gateway has not said anything yet",
    Status.UNKNOWN: "has an unknown outcome: the answer of the gateway got lost",
    Status.PENDING: "is pending: the bank has not decided yet",
    Status.FAILED: "failed",
    Status.AUTHORIZED: "is authorized: the money is reserved, but not captured",
    Status.CAPTURED: "is captured: the money moved",
}


@dataclass(frozen=True)
class Evidence:
    id: str
    kind: str
    text: str
    trusted: bool = True  # False: written by a customer or somebody else outside

    def as_dict(self) -> dict[str, object]:
        return {"id": self.id, "kind": self.kind, "text": self.text, "trusted": self.trusted}


def collect(session: Session, payment: Payment) -> list[Evidence]:
    found: list[Evidence] = []

    def add(kind: str, text: str, *, trusted: bool = True) -> None:
        found.append(Evidence(f"E{len(found) + 1}", kind, text, trusted))

    order = payment.order
    if order is not None:
        add(
            "order",
            f"Order {order.id} is about {money.show(order.amount, order.currency)} and is "
            f"{order.status}.",
        )
    else:
        add("order", f"Payment {payment.id} belongs to no order that InvarPay knows.")
    for other in order.payments if order else [payment]:
        this = "The payment in question" if other.id == payment.id else "Another payment"
        text = (
            f"{this}, {other.id} over {money.show(other.amount, other.currency)}, "
            f"{MEANING[other.state]}."
        )
        if other.booked_to == ledger.OWED:
            text += " The books say that this money is owed to the customer."
        elif other.booked_to == ledger.UNEXPLAINED:
            text += " The books call this money unexplained."
        if other.refunded:
            text += f" {money.show(other.refunded, other.currency)} of it was refunded."
        add("payment", text)
        if other.id == payment.id and payment.error:
            add("gateway message", payment.error, trusted=False)
    for refund in session.scalars(
        select(Refund).where(Refund.payment_id == payment.id).order_by(Refund.created_at)
    ):
        add(
            "refund",
            f"A refund of {money.show(refund.amount, refund.currency)} is {refund.status}.",
        )
    row = session.scalar(select(SettlementRow).where(SettlementRow.payment_id == payment.id))
    if row is not None:
        add(
            "settlement",
            f"The gateway paid it out. Compared with our books: {row.verdict}. {row.why}",
        )
    for incident in session.scalars(
        select(Incident)
        .where(Incident.payment_id == payment.id, Incident.status == "open")
        .order_by(Incident.opened_at)
    ):
        add("incident", incident.text)
    events = session.scalars(
        select(AuditEvent)
        .where(AuditEvent.payment_id == payment.id)
        .order_by(AuditEvent.number.desc())
        .limit(8)
    ).all()
    for event in reversed(events):
        source = event.details.get("source")
        how = f" (learned from: {source})" if source else ""
        add("history", f"{event.at:%d %b %H:%M:%S} UTC, {event.actor}: {event.action}{how}.")
    if order is not None and order.note:
        add("customer note", order.note[:1000], trusted=False)
    return found
