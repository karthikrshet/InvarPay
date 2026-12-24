"""
A payment gateway of our own, with books of its own.

It behaves like Razorpay where that matters (ids, statuses, signed webhooks, the settlement
report), and it can be broken on purpose: answers get lost, webhooks do not arrive or arrive three
times, a failed payment succeeds two hours later. Its books are the truth against which the lab
measures. InvarPay never looks into them; it only gets the answers and webhooks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, String, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from invarpay import money
from invarpay.clock import new_id, now
from invarpay.db import Database, UtcTime
from invarpay.errors import AnswerLost, Refused
from invarpay.gateways import GatewayPayment, GatewayRefund, read_payment, read_refund

WEBHOOK_SECRET = "sandbox-webhook-secret"  # noqa: S105  (a sandbox has nothing to protect)


class Books(DeclarativeBase):
    type_annotation_map = {datetime: UtcTime(), dict[str, Any]: JSON()}  # noqa: RUF012


class GwOrder(Books):
    __tablename__ = "gw_orders"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    receipt: Mapped[str] = mapped_column(String(80), unique=True)
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3))


class GwPayment(Books):
    __tablename__ = "gw_payments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    order_id: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3))
    refunded: Mapped[int] = mapped_column(default=0)
    method: Mapped[str] = mapped_column(String(20), default="upi")
    error: Mapped[str] = mapped_column(String(255), default="")
    settlement_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(default=now)


class GwRefund(Books):
    __tablename__ = "gw_refunds"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    payment_id: Mapped[str] = mapped_column(String(40), index=True)
    receipt: Mapped[str] = mapped_column(String(80), unique=True)
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3))
    settlement_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(default=now)


class GwWebhook(Books):
    __tablename__ = "gw_webhooks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    event: Mapped[str] = mapped_column(String(40))
    receipt: Mapped[str] = mapped_column(String(80), index=True)
    body: Mapped[dict[str, Any]] = mapped_column()
    sent: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)


class GwRow(Books):
    """A row of the settlement report."""

    __tablename__ = "gw_rows"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(40), index=True)
    receipt: Mapped[str] = mapped_column(String(80), default="", index=True)
    settled_at: Mapped[datetime] = mapped_column()
    body: Mapped[dict[str, Any]] = mapped_column()


@dataclass(frozen=True)
class Webhook:
    event_id: str
    event: str
    body: bytes
    signature: str


@dataclass
class Trouble:
    """What is going to go wrong. The names are those of the methods of the gateway."""

    answer_lost: list[str] = field(default_factory=list)  # done, but the answer gets lost
    request_lost: list[str] = field(default_factory=list)  # never arrives
    webhooks_lost: bool = False
    down: bool = False
    decline: int = 0  # so many of the next charges are declined
    accepts_second_payment: bool = False  # Razorpay does not, other gateways do


def sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Sandbox:
    name = "sandbox"
    can_charge = True

    def __init__(
        self, database: Database, account: str = "shop", fee_bps: int = 200, tax_bps: int = 1800
    ) -> None:
        self.db = database
        self.account = account
        self.trouble = Trouble()
        self.fee_bps = fee_bps
        self.tax_bps = tax_bps
        Books.metadata.create_all(database.engine)

    # What a merchant can do

    def _arrive(self, call: str) -> None:
        if self.trouble.down:
            raise AnswerLost("The gateway does not answer")
        if call in self.trouble.request_lost:
            self.trouble.request_lost.remove(call)
            raise AnswerLost("The connection broke, and no answer came")

    def _answer(self, call: str) -> None:
        if call in self.trouble.answer_lost:
            self.trouble.answer_lost.remove(call)
            raise AnswerLost("The connection broke, and no answer came")

    def create_order(self, amount: int, currency: str, receipt: str) -> str:
        """The same receipt gives the same order, like `unique_receipt` at Razorpay."""
        self._arrive("create_order")
        with self.db.tx() as session:
            order = session.scalar(select(GwOrder).where(GwOrder.receipt == receipt))
            if order is None:
                order = GwOrder(
                    id=new_id("order"),
                    account=self.account,
                    receipt=receipt,
                    amount=amount,
                    currency=currency,
                )
                session.add(order)
            elif (order.account, order.amount, order.currency) != (self.account, amount, currency):
                raise Refused("This receipt was used for a different amount")
            order_id = order.id
        self._answer("create_order")
        return order_id

    def charge(self, order_id: str) -> GatewayPayment:
        self._arrive("charge")
        outcome = "decline" if self.trouble.decline else "success"
        self.trouble.decline = max(0, self.trouble.decline - 1)
        payment = self.pay(order_id, outcome)
        self._answer("charge")
        return payment

    def payments_of(self, order_id: str) -> list[GatewayPayment]:
        self._arrive("payments_of")
        with self.db.read() as session:
            rows = session.scalars(
                select(GwPayment)
                .where(GwPayment.order_id == order_id, GwPayment.account == self.account)
                .order_by(GwPayment.created_at)
            )
            return [read_payment(self._entity(row)) for row in rows]

    def refund(self, payment_id: str, amount: int, key: str) -> GatewayRefund:
        """The same key gives the same refund."""
        self._arrive("refund")
        with self.db.tx() as session:
            payment = session.get(GwPayment, payment_id)
            if payment is None or payment.account != self.account:
                raise Refused("The id provided does not exist")
            refund = session.scalar(select(GwRefund).where(GwRefund.receipt == key))
            if refund is None:
                if payment.status != "captured":
                    raise Refused("The payment has not been captured")
                if payment.refunded + amount > payment.amount:
                    raise Refused("The total refund amount is greater than the refundable amount")
                refund = GwRefund(
                    id=new_id("rfnd"),
                    account=self.account,
                    payment_id=payment_id,
                    receipt=key,
                    amount=amount,
                    currency=payment.currency,
                )
                payment.refunded += amount
                session.add(refund)
                session.flush()
                self._queue(session, "refund.processed", payment, refund)
            result = read_refund(self._refund_entity(refund))
        self._answer("refund")
        return result

    def refunds_of(self, payment_id: str) -> list[GatewayRefund]:
        self._arrive("refunds_of")
        with self.db.read() as session:
            rows = session.scalars(
                select(GwRefund).where(
                    GwRefund.payment_id == payment_id, GwRefund.account == self.account
                )
            )
            return [read_refund(self._refund_entity(row)) for row in rows]

    def settlement_rows(self, year: int, month: int, day: int | None) -> list[dict[str, Any]]:
        self._arrive("settlement_rows")
        with self.db.read() as session:
            return [
                row.body
                for row in session.scalars(
                    select(GwRow).where(GwRow.account == self.account).order_by(GwRow.id)
                )
                if (row.settled_at.year, row.settled_at.month) == (year, month)
                and day in (None, row.settled_at.day)
            ]

    # What customers and banks do. InvarPay cannot call these.

    def pay(
        self, order_id: str, outcome: str = "success", amount: int | None = None, method: str = ""
    ) -> GatewayPayment:
        """A customer pays an order: success, decline or pending."""
        with self.db.tx() as session:
            order = session.get(GwOrder, order_id)
            if order is None or order.account != self.account:
                raise Refused("The id provided does not exist")
            paid = select(GwPayment.id).where(
                GwPayment.order_id == order_id, GwPayment.status == "captured"
            )
            if session.scalar(paid) and not self.trouble.accepts_second_payment:
                raise Refused("The order is already paid", "ORDER_ALREADY_PAID")
            status = {"success": "captured", "decline": "failed", "pending": "created"}[outcome]
            payment = GwPayment(
                id=new_id("pay"),
                account=self.account,
                order_id=order_id,
                status=status,
                amount=amount or order.amount,
                currency=order.currency,
                method=method or "upi",
                error="Payment was declined by the bank" if status == "failed" else "",
            )
            session.add(payment)
            session.flush()
            if status != "created":
                self._queue(session, f"payment.{status}", payment)
            return read_payment(self._entity(payment))

    def time_out(self, payment_id: str) -> None:
        """The bank said nothing for ten minutes, so the gateway calls the payment failed."""
        self._change(payment_id, "failed", "Payment timed out at the bank")

    def bank_says_yes(self, payment_id: str) -> None:
        """The bank answers after all. This happens up to three days later."""
        self._change(payment_id, "captured", "")

    def _change(self, payment_id: str, status: str, error: str) -> None:
        with self.db.tx() as session:
            payment = session.get(GwPayment, payment_id)
            if payment is None or payment.account != self.account:
                raise Refused("The id provided does not exist")
            payment.status, payment.error = status, error
            self._queue(session, f"payment.{status}", payment)

    def settle(
        self,
        *,
        fee_bps: int | None = None,
        leave_out: set[str] | None = None,
        again: set[str] | None = None,
    ) -> dict[str, Any] | None:
        """
        Pay out what is held. The arguments make the mistakes that a merchant should notice: a
        higher fee, payments that are left out, payments that are paid out again.
        """
        rate = self.fee_bps if fee_bps is None else fee_bps
        settlement_id, utr = new_id("setl"), new_id("utr").upper().replace("_", "")
        time = now()
        net = 0
        rows = 0
        with self.db.tx() as session:
            payments = session.scalars(
                select(GwPayment)
                .where(
                    GwPayment.account == self.account,
                    GwPayment.status == "captured",
                    GwPayment.settlement_id.is_(None) | GwPayment.id.in_(again or set()),
                    GwPayment.id.not_in(leave_out or set()),
                )
                .order_by(GwPayment.created_at)
            ).all()
            refunds = session.scalars(
                select(GwRefund).where(
                    GwRefund.account == self.account,
                    GwRefund.settlement_id.is_(None),
                    GwRefund.payment_id.not_in(leave_out or set()),
                )
            ).all()

            def row(kind: str, entity: GwPayment | GwRefund, **values: Any) -> None:
                order_id = entity.order_id if isinstance(entity, GwPayment) else None
                payment_id = entity.payment_id if isinstance(entity, GwRefund) else entity.id
                if order_id is None:
                    order_id = session.get_one(GwPayment, payment_id).order_id
                receipt = session.get_one(GwOrder, order_id).receipt
                body = {
                    "entity_id": entity.id,
                    "type": kind,
                    "debit": 0,
                    "credit": 0,
                    "amount": entity.amount,
                    "currency": entity.currency,
                    "fee": 0,
                    "tax": 0,
                    "on_hold": False,
                    "settled": True,
                    "created_at": int(entity.created_at.timestamp()),
                    "settled_at": int(time.timestamp()),
                    "settlement_id": settlement_id,
                    "payment_id": payment_id if kind == "refund" else None,
                    "settlement_utr": utr,
                    "order_id": order_id,
                    "order_receipt": receipt,
                    **values,
                }
                session.add(
                    GwRow(account=self.account, receipt=receipt, settled_at=time, body=body)
                )

            for payment in payments:
                fee = money.share(payment.amount, rate)
                tax = money.share(fee, self.tax_bps)
                credit = payment.amount - fee - tax
                row("payment", payment, credit=credit, fee=fee + tax, tax=tax)
                payment.settlement_id = settlement_id
                net += credit
                rows += 1
            for refund in refunds:
                row("refund", refund, debit=refund.amount)
                refund.settlement_id = settlement_id
                net -= refund.amount
                rows += 1
        return {"id": settlement_id, "utr": utr, "net": net} if rows else None

    # Webhooks

    def _entity(self, payment: GwPayment) -> dict[str, Any]:
        fully = payment.refunded and payment.refunded == payment.amount
        return {
            "id": payment.id,
            "entity": "payment",
            "order_id": payment.order_id,
            "status": "refunded" if fully else payment.status,
            "amount": payment.amount,
            "currency": payment.currency,
            "amount_refunded": payment.refunded,
            "method": payment.method,
            "error_description": payment.error or None,
        }

    @staticmethod
    def _refund_entity(refund: GwRefund) -> dict[str, Any]:
        return {
            "id": refund.id,
            "entity": "refund",
            "payment_id": refund.payment_id,
            "amount": refund.amount,
            "currency": refund.currency,
            "status": "processed",
            "receipt": refund.receipt,
        }

    def _queue(
        self, session: Session, event: str, payment: GwPayment, refund: GwRefund | None = None
    ) -> None:
        payload = {"payment": {"entity": self._entity(payment)}}
        if refund is not None:
            payload["refund"] = {"entity": self._refund_entity(refund)}
        body = {
            "entity": "event",
            "event": event,
            "contains": list(payload),
            "payload": payload,
            "created_at": int(now().timestamp()),
        }
        receipt = session.get_one(GwOrder, payment.order_id).receipt
        session.add(
            GwWebhook(
                id=new_id("evt"), account=self.account, event=event, receipt=receipt, body=body
            )
        )

    def webhooks(self) -> list[Webhook]:
        """Take the webhooks that wait to be sent."""
        with self.db.tx() as session:
            waiting = session.scalars(
                select(GwWebhook)
                .where(GwWebhook.account == self.account, GwWebhook.sent.is_(False))
                .order_by(GwWebhook.created_at, GwWebhook.id)
            ).all()
            result = []
            for webhook in waiting:
                webhook.sent = True
                body = json.dumps(webhook.body, separators=(",", ":")).encode()
                result.append(Webhook(webhook.id, webhook.event, body, sign(body)))
            return result

    # The truth, for the lab

    def truth(self) -> dict[str, dict[str, int]]:
        """For every receipt: how often the customer was charged, and what the merchant holds."""
        result: dict[str, dict[str, int]] = {}
        with self.db.read() as session:
            rows = session.execute(
                select(
                    GwOrder.receipt,
                    func.count(GwPayment.id),
                    func.coalesce(func.sum(GwPayment.amount), 0),
                    func.coalesce(func.sum(GwPayment.refunded), 0),
                )
                .outerjoin(
                    GwPayment,
                    (GwPayment.order_id == GwOrder.id) & (GwPayment.status == "captured"),
                )
                .where(GwOrder.account == self.account)
                .group_by(GwOrder.receipt)
            )
            for receipt, times, charged, refunded in rows:
                result[receipt] = {
                    "charges": times,
                    "charged": int(charged),
                    "refunded": int(refunded),
                    "kept": int(charged) - int(refunded),
                }
        return result

    def held(self) -> int:
        """What the gateway still has to pay out."""
        with self.db.read() as session:
            payments = session.scalar(
                select(func.coalesce(func.sum(GwPayment.amount), 0)).where(
                    GwPayment.account == self.account,
                    GwPayment.status == "captured",
                    GwPayment.settlement_id.is_(None),
                )
            )
            refunds = session.scalar(
                select(func.coalesce(func.sum(GwRefund.amount), 0)).where(
                    GwRefund.account == self.account, GwRefund.settlement_id.is_(None)
                )
            )
        return int(payments or 0) - int(refunds or 0)
