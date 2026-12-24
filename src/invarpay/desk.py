"""
The desk: everything InvarPay does with orders, payments and refunds of one merchant.

Two habits make it safe. First, an intention is written down and committed before the gateway is
asked, so a crash in between leaves a trace that `sweep` finds. Second, no transaction is open
while waiting for the gateway, and whatever the gateway says goes through one single door,
`_apply_payment`, no matter if it came as an answer, as a webhook or from a check.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from invarpay import audit, ledger, money
from invarpay.clock import new_id, now
from invarpay.db import Database
from invarpay.errors import AnswerLost, BadSignature, Conflict, InvarPayError, NotFound, Refused
from invarpay.gate import Decision, Facts, decide
from invarpay.gateways import Gateway, GatewayPayment, GatewayRefund, read_payment, read_refund
from invarpay.models import Approval, Delivery, Incident, Order, Payment, Refund
from invarpay.states import OPEN, Status, from_gateway, merge

logger = logging.getLogger("invarpay")

# How long a payment without a clear outcome is looked at. Razorpay asks the bank for three days.
WATCH = timedelta(hours=84)
# A payment that the gateway never heard of. After this time it is certain that it never arrived.
GRACE = timedelta(minutes=15)
APPROVAL_LASTS = timedelta(days=3)


class Desk:
    def __init__(self, database: Database, gateway: Gateway, merchant_id: str) -> None:
        self.db = database
        self.gateway = gateway
        self.merchant_id = merchant_id

    @contextmanager
    def tx(self) -> Iterator[Session]:
        """
        A change of the books of this merchant. The first thing it does is to lock the merchant,
        so two changes can neither read the same "not paid yet" nor wait for each other in a ring.
        """
        with self.db.tx() as session:
            audit.lock(session, self.merchant_id)
            yield session

    # Looking things up

    def _order(self, session: Session, order_id: str) -> Order:
        query = select(Order).where(Order.id == order_id, Order.merchant_id == self.merchant_id)
        order = session.scalar(query)
        if order is None:
            raise NotFound("There is no such order")
        return order

    def _payment(self, session: Session, payment_id: str) -> Payment:
        query = select(Payment).where(
            Payment.id == payment_id, Payment.merchant_id == self.merchant_id
        )
        payment = session.scalar(query)
        if payment is None:
            raise NotFound("There is no such payment")
        return payment

    def facts(
        self, session: Session, payment: Payment | None, order: Order | None, actor: str = ""
    ) -> Facts:
        payments = tuple(p.state for p in order.payments) if order else ()
        by_ai = actor.startswith(("ai:", "agent:"))
        if payment is None:
            return Facts(payments, currency=order.currency if order else "INR", by_ai=by_ai)
        running = session.scalar(
            select(func.coalesce(func.sum(Refund.amount), 0)).where(
                Refund.payment_id == payment.id, Refund.status.in_(("requested", "unknown"))
            )
        )
        captured = payment.amount if payment.state is Status.CAPTURED else 0
        gone = payment.refunded + int(running or 0)
        return Facts(
            payments=payments or (payment.state,),
            captured=captured,
            refunded=payment.refunded,
            refunds_running=int(running or 0),
            owed=max(0, captured - gone) if payment.booked_to == ledger.OWED else 0,
            fine=order is not None
            and order.status in ("paid", "part refunded", "refunded")
            and not any(
                p.state in OPEN or (p.booked_to not in ("", ledger.SALES) and p.refunded < p.amount)
                for p in order.payments
            ),
            currency=payment.currency,
            by_ai=by_ai,
        )

    # Orders

    def create_order(
        self,
        amount: int,
        currency: str = "INR",
        *,
        key: str,
        actor: str,
        reference: str = "",
        description: str = "",
        note: str = "",
    ) -> Order:
        """The same key gives the same order, however often it is asked for."""
        with self.tx() as session:
            order = session.scalar(
                select(Order).where(
                    Order.merchant_id == self.merchant_id, Order.idempotency_key == key
                )
            )
            if order is not None:
                if (order.amount, order.currency) != (amount, currency.upper()):
                    raise Conflict("This Idempotency-Key was used for a different amount")
            else:
                order = Order(
                    id=new_id("ord"),
                    merchant_id=self.merchant_id,
                    amount=amount,
                    currency=currency.upper(),
                    idempotency_key=key,
                    reference=reference,
                    description=description,
                    note=note,
                )
                session.add(order)
                session.flush()
                audit.record(
                    session,
                    self.merchant_id,
                    actor,
                    "order.created",
                    order_id=order.id,
                    amount=amount,
                    currency=order.currency,
                )
        try:
            self._register(order.id)
        except AnswerLost:
            # Not dramatic: our order id is the receipt, so the next try finds the same order
            logger.info("Order %s is not registered at the gateway yet", order.id)
        return self.order(order.id)

    def _register(self, order_id: str) -> str:
        """Make sure that the order exists at the gateway, exactly once."""
        order = self.order(order_id)
        if order.gateway_order_id:
            return order.gateway_order_id
        gateway_id = self.gateway.create_order(order.amount, order.currency, order.id)
        with self.tx() as session:
            self._order(session, order_id).gateway_order_id = gateway_id
        return gateway_id

    def order(self, order_id: str) -> Order:
        with self.db.read() as session:
            order = self._order(session, order_id)
            _ = order.payments
            return order

    def payment(self, payment_id: str) -> Payment:
        with self.db.read() as session:
            payment = self._payment(session, payment_id)
            _ = payment.order
            return payment

    # Paying

    def pay(self, order_id: str, *, key: str, actor: str) -> Payment:
        """
        Start a payment. If an earlier one has no known outcome, the gateway is asked first; only
        when it is certain that nothing was paid, a new one starts.
        """
        with self.db.read() as session:
            known = self._same_key(session, order_id, key)
        if known is not None:
            return known
        if any(p.state in OPEN for p in self.order(order_id).payments):
            self.check(order_id, actor)
        gateway_id = self._register(order_id)

        with self.tx() as session:
            order = self._order(session, order_id)
            known = self._same_key(session, order_id, key)
            if known is not None:
                return known  # the same request came twice, at the same moment
            if not self.gateway.can_charge:
                # The customer may open the same page again. It can be paid once.
                waiting = [
                    p
                    for p in order.payments
                    if p.state in (Status.INITIATED, Status.UNKNOWN) and not p.gateway_payment_id
                ]
                if waiting:
                    return waiting[0]
            decision = decide("retry", self.facts(session, None, order))
            if order.payments and not decision.allowed:
                raise Conflict(f"{decision.why}.")
            payment = Payment(
                id=new_id("pay"),
                merchant_id=self.merchant_id,
                order_id=order.id,
                amount=order.amount,
                currency=order.currency,
                idempotency_key=key,
                next_check_at=now() + timedelta(seconds=30),
            )
            session.add(payment)
            session.flush()
            audit.record(
                session,
                self.merchant_id,
                actor,
                "payment.started",
                order_id=order.id,
                payment_id=payment.id,
                amount=payment.amount,
                attempt=len(order.payments) + 1,
            )
        # Now it is written down. Whatever happens from here on can be found again.
        if not self.gateway.can_charge:
            return self.payment(payment.id)
        try:
            answer = self.gateway.charge(gateway_id)
        except AnswerLost as error:
            self._lost(payment.id, str(error))
        except Refused as error:
            self._refused(payment.id, error)
        else:
            self._news(answer, "answer")
        return self.payment(payment.id)

    def _same_key(self, session: Session, order_id: str, key: str) -> Payment | None:
        payment = session.scalar(
            select(Payment).where(
                Payment.merchant_id == self.merchant_id, Payment.idempotency_key == key
            )
        )
        if payment is not None and payment.order_id != order_id:
            raise Conflict("This Idempotency-Key was used for another order")
        return payment

    def _lost(self, payment_id: str, why: str) -> None:
        with self.tx() as session:
            payment = self._payment(session, payment_id)
            if payment.state is not Status.INITIATED:
                return  # a webhook was faster than the timeout
            payment.status = Status.UNKNOWN.value
            payment.error = why
            audit.record(
                session,
                self.merchant_id,
                "invarpay",
                "payment.unknown",
                order_id=payment.order_id,
                payment_id=payment.id,
                why=why,
            )

    def _refused(self, payment_id: str, error: Refused) -> None:
        with self.tx() as session:
            payment = self._payment(session, payment_id)
            if payment.state in (Status.INITIATED, Status.UNKNOWN):
                payment.status = Status.FAILED.value
                payment.error = str(error)[:255]
                payment.next_check_at = None
                audit.record(
                    session,
                    self.merchant_id,
                    "gateway",
                    "payment.refused",
                    order_id=payment.order_id,
                    payment_id=payment.id,
                    why=str(error),
                )
        if error.code == "ORDER_ALREADY_PAID":
            self.check(self.payment(payment_id).order_id or "", "invarpay")

    # News from the gateway

    def _news(self, report: GatewayPayment, source: str) -> str | None:
        """Write down what the gateway said about one payment. Returns the id of our payment."""
        with self.tx() as session:
            payment = self._apply_payment(session, report, source)
            return payment.id if payment else None

    def _apply_payment(self, session: Session, report: GatewayPayment, source: str) -> Payment:
        """The only place where the status of a payment changes because of the gateway."""
        order = None
        if report.order_id:
            order = session.scalar(
                select(Order).where(
                    Order.merchant_id == self.merchant_id,
                    Order.gateway_order_id == report.order_id,
                )
            )
        payment = session.scalar(
            select(Payment).where(
                Payment.merchant_id == self.merchant_id, Payment.gateway_payment_id == report.id
            )
        )
        if payment is None and order is not None:
            # The payment that we started and that has no name at the gateway yet
            payment = next(
                (
                    p
                    for p in order.payments
                    if p.gateway_payment_id is None
                    and p.state in (Status.INITIATED, Status.UNKNOWN)
                ),
                None,
            )
        news = from_gateway(report.status)
        if payment is None:
            # Paid in a second try on the gateway's page, or not from us at all
            payment = Payment(
                id=new_id("pay"),
                merchant_id=self.merchant_id,
                order_id=order.id if order else None,
                amount=report.amount,
                currency=report.currency,
                idempotency_key=f"gateway:{report.id}",
                status=Status.INITIATED.value,
            )
            session.add(payment)
            session.flush()
        payment.gateway_payment_id = report.id
        payment.amount = report.amount
        payment.currency = report.currency
        payment.method = report.method or payment.method
        before = payment.state
        after = merge(before, news)
        if after is before:
            return payment
        payment.status = after.value
        payment.error = report.error if after is Status.FAILED else ""
        payment.next_check_at = None if after is Status.CAPTURED else _next_check(payment)
        audit.record(
            session,
            self.merchant_id,
            "gateway",
            f"payment.{after.value}",
            order_id=payment.order_id,
            payment_id=payment.id,
            source=source,
            before=before.value,
            amount=report.amount,
            gateway_payment_id=report.id,
            **({"why": report.error} if report.error else {}),
        )
        if after is Status.CAPTURED:
            payment.captured_at = now()
            self._book_capture(session, payment, order, before)
        elif order is not None and order.status == "open" and after is Status.AUTHORIZED:
            order.status = "authorized"
        return payment

    def _book_capture(
        self, session: Session, payment: Payment, order: Order | None, before: Status
    ) -> None:
        """Money arrived. Decide what it is before calling it a sale."""
        amount = money.show(payment.amount, payment.currency)
        account = ledger.SALES
        others = [
            p
            for p in (order.payments if order else [])
            if p.id != payment.id and p.state is Status.CAPTURED
        ]
        if order is None:
            account = ledger.UNEXPLAINED
            self._incident(
                session,
                "stranger",
                payment,
                f"{amount} arrived for an order that InvarPay does not know.",
            )
        elif (payment.amount, payment.currency) != (order.amount, order.currency):
            account = ledger.UNEXPLAINED
            order.status = "review" if not others else order.status
            self._incident(
                session,
                "wrong-amount",
                payment,
                f"{amount} arrived, but the order is about "
                f"{money.show(order.amount, order.currency)}. Do not send anything yet.",
            )
        elif others:
            account = ledger.OWED
            self._incident(
                session,
                "paid-twice",
                payment,
                f"The customer paid this order twice. {amount} has to go back.",
            )
            self._propose(
                session,
                "refund",
                "invarpay",
                payment=payment,
                amount=payment.amount,
                reason="The customer paid twice",
            )
        else:
            order.status = "paid"
            order.paid_at = now()
            if before is Status.FAILED:
                self._incident(
                    session,
                    "late-success",
                    payment,
                    f"This payment was reported as failed, and {amount} arrived after all. The "
                    "order is paid now.",
                )
        payment.booked_to = account
        ledger.post(
            session,
            self.merchant_id,
            f"capture:{payment.gateway_payment_id}",
            f"Payment {payment.gateway_payment_id}",
            payment.currency,
            [(ledger.GATEWAY, payment.amount, 0), (account, 0, payment.amount)],
            order_id=payment.order_id,
        )

    def _incident(
        self,
        session: Session,
        kind: str,
        payment: Payment | None,
        text: str,
        *,
        about: str = "",
        amount: int | None = None,
        currency: str = "INR",
    ) -> None:
        subject = about or (payment.id if payment else "")
        found = select(Incident.id).where(
            Incident.merchant_id == self.merchant_id,
            Incident.kind == kind,
            Incident.about == subject,
        )
        if session.scalar(found):
            return
        incident = Incident(
            id=new_id("inc"),
            merchant_id=self.merchant_id,
            kind=kind,
            about=subject,
            order_id=payment.order_id if payment else None,
            payment_id=payment.id if payment else None,
            amount=payment.amount if payment and amount is None else amount or 0,
            currency=payment.currency if payment else currency,
            text=text,
        )
        session.add(incident)
        audit.record(
            session,
            self.merchant_id,
            "invarpay",
            "incident.opened",
            order_id=incident.order_id,
            payment_id=incident.payment_id,
            kind=kind,
            text=text,
        )

    def close_incident(self, incident_id: str, note: str, actor: str) -> None:
        if not note.strip():
            raise InvarPayError("Say in a few words how it was solved")
        with self.tx() as session:
            incident = session.scalar(
                select(Incident).where(
                    Incident.id == incident_id, Incident.merchant_id == self.merchant_id
                )
            )
            if incident is None:
                raise NotFound("There is no such incident")
            if incident.status == "closed":
                raise Conflict("This incident is closed already")
            incident.status, incident.closed_at = "closed", now()
            incident.closing_note = note.strip()
            audit.record(
                session,
                self.merchant_id,
                actor,
                "incident.closed",
                order_id=incident.order_id,
                payment_id=incident.payment_id,
                kind=incident.kind,
                note=incident.closing_note,
            )

    # Webhooks

    def webhook(self, body: bytes, signature: str, event_id: str, secret: str) -> dict[str, str]:
        """
        Take a webhook. The signature is checked over the raw bytes, before anything is parsed.

        There is no limit on its age: Razorpay repeats a delivery for 24 hours, so an old one is
        usually an honest one. A copy sent by an attacker does no harm either, since the same
        news twice changes nothing.
        """
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not secret or not hmac.compare_digest(expected.encode(), signature.encode()):
            raise BadSignature("The signature does not fit the body")
        try:
            data = json.loads(body)
            event = str(data["event"])
            payload = data.get("payload") or {}
            payment = (payload.get("payment") or {}).get("entity")
            refund = (payload.get("refund") or {}).get("entity")
            payment_news = read_payment(payment) if payment else None
            refund_news = read_refund(refund) if refund else None
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise InvarPayError("This is not an event that InvarPay can read") from error
        event_id = event_id or hashlib.sha256(body).hexdigest()

        with self.tx() as session:
            seen = session.scalar(
                select(Delivery).where(
                    Delivery.merchant_id == self.merchant_id, Delivery.event_id == event_id
                )
            )
            if seen is not None:
                seen.times += 1
                return {"status": "seen before", "event_id": event_id}
            session.add(
                Delivery(
                    id=new_id("dlv"),
                    merchant_id=self.merchant_id,
                    event_id=event_id,
                    event=event,
                    subject=payment_news.id if payment_news else "",
                    body=_without_personal_data(data),
                )
            )
            session.flush()
            if payment_news is None:
                return {"status": "noted", "event_id": event_id}
            self._apply_payment(session, payment_news, "webhook")
            if refund_news is not None:
                self._apply_refund(session, refund_news, "webhook")
        return {"status": "processed", "event_id": event_id}

    # Asking the gateway

    def check(self, order_id: str, actor: str) -> dict[str, Any]:
        """
        Ask the gateway what really happened to an order, and write it down. This only reads at
        the gateway, so it is always allowed, by anybody.
        """
        gateway_id = self._register(order_id)
        payments = self.gateway.payments_of(gateway_id)
        refunds = [r for p in payments if p.refunded for r in self.gateway.refunds_of(p.id)]
        settled = 0
        with self.tx() as session:
            for report in payments:
                self._apply_payment(session, report, "check")
            for refund in refunds:
                self._apply_refund(session, refund, "check")
            order = self._order(session, order_id)
            session.refresh(order, ["payments"])
            for payment in order.payments:
                if payment.gateway_payment_id or payment.state not in (
                    Status.INITIATED,
                    Status.UNKNOWN,
                ):
                    continue
                # The gateway has never heard of it. Right after a lost answer this can also mean
                # that the gateway is slow, so it is believed only after a while.
                if now() - payment.created_at < GRACE:
                    continue
                payment.status = Status.FAILED.value
                payment.error = "It never reached the gateway"
                payment.next_check_at = None
                settled += 1
                audit.record(
                    session,
                    self.merchant_id,
                    "gateway",
                    "payment.never-arrived",
                    order_id=order.id,
                    payment_id=payment.id,
                    minutes_waited=int((now() - payment.created_at).total_seconds() // 60),
                )
            audit.record(
                session,
                self.merchant_id,
                actor,
                "order.checked",
                order_id=order.id,
                gateway_knows=len(payments),
                statuses=[p.status for p in payments],
            )
            return {
                "order_id": order.id,
                "status": order.status,
                "payments": [
                    {"id": p.id, "status": p.status, "amount": p.amount, "refunded": p.refunded}
                    for p in order.payments
                ],
                "gateway_knows": len(payments),
                "certain": all(
                    p.state not in (Status.INITIATED, Status.UNKNOWN) for p in order.payments
                ),
            }

    def sweep(self, limit: int = 100) -> dict[str, int]:
        """
        One round of the worker: ask about everything whose outcome is not certain. Calling it
        twice at the same time costs a request too many, and nothing else.
        """
        time = now()
        with self.db.read() as session:
            due = session.scalars(
                select(Payment)
                .where(
                    Payment.merchant_id == self.merchant_id,
                    Payment.next_check_at <= time,
                    Payment.order_id.is_not(None),
                )
                .order_by(Payment.next_check_at)
                .limit(limit)
            ).all()
            unfinished = session.scalars(
                select(Approval).where(
                    Approval.merchant_id == self.merchant_id, Approval.status == "approved"
                )
            ).all()
            refunds = session.scalars(
                select(Refund.id)
                .where(
                    Refund.merchant_id == self.merchant_id,
                    Refund.status.in_(("requested", "unknown")),
                )
                .limit(limit)
            ).all()
        done = {"checked": 0, "no_answer": 0, "refunds": 0}
        for order_id in dict.fromkeys(p.order_id for p in due if p.order_id):
            try:
                self.check(order_id, "worker")
                done["checked"] += 1
            except AnswerLost:
                done["no_answer"] += 1
            except InvarPayError as error:
                logger.warning("Order %s could not be checked: %s", order_id, error)
        for approval in unfinished:  # the server crashed right after somebody said yes
            try:
                self._finish(approval)
            except InvarPayError as error:
                logger.warning("Approval %s could not be finished: %s", approval.id, error)
        for refund_id in refunds:
            try:
                self._send_refund(refund_id)
                done["refunds"] += 1
            except AnswerLost:
                done["no_answer"] += 1
        with self.tx() as session:
            for payment in due:
                row = self._payment(session, payment.id)
                if row.state is Status.INITIATED:
                    row.status = Status.UNKNOWN.value
                    row.error = "No news from the gateway"
                    audit.record(
                        session,
                        self.merchant_id,
                        "worker",
                        "payment.unknown",
                        order_id=row.order_id,
                        payment_id=row.id,
                        why=row.error,
                    )
                if row.next_check_at and row.next_check_at <= now():
                    row.next_check_at = _next_check(row)
                    if row.next_check_at is None and row.state is not Status.FAILED:
                        self._incident(
                            session,
                            "no-answer",
                            row,
                            "The gateway has not given an answer about this payment for three "
                            "days. Ask its support.",
                        )
            for old in session.scalars(
                select(Approval).where(
                    Approval.merchant_id == self.merchant_id,
                    Approval.status == "waiting",
                    Approval.expires_at <= now(),
                )
            ):
                old.status = "expired"
            session.flush()
            for owed in session.scalars(
                select(Payment).where(
                    Payment.merchant_id == self.merchant_id,
                    Payment.booked_to == ledger.OWED,
                    Payment.refunded < Payment.amount,
                )
            ):
                # What belongs to a customer stays on the desk until it is given back
                facts = self.facts(session, owed, owed.order, "ai:invarpay")
                asked = select(Approval.id).where(
                    Approval.payment_id == owed.id, Approval.status.in_(("waiting", "rejected"))
                )
                if facts.owed and not session.scalar(asked):
                    self._propose(
                        session,
                        "refund",
                        "invarpay",
                        payment=owed,
                        amount=facts.owed,
                        reason="The customer paid twice",
                    )
        return done

    # Refunds, and other actions that a person has to allow

    def propose(
        self,
        action: str,
        actor: str,
        *,
        order_id: str | None = None,
        payment_id: str | None = None,
        amount: int = 0,
        reason: str = "",
    ) -> Approval:
        """Ask for an action with money. The gate decides whether a person even gets to see it."""
        if action not in ("retry", "refund"):
            raise InvarPayError("Only a retry or a refund needs an approval")
        with self.tx() as session:
            payment = self._payment(session, payment_id) if payment_id else None
            order = self._order(session, order_id) if order_id else None
            if payment is None and (order is None or action == "refund"):
                raise InvarPayError("Say which payment, or which order")
            order = order or (payment.order if payment else None)
            decision = decide(action, self.facts(session, payment, order, actor), amount)
            if not decision.allowed:
                audit.record(
                    session,
                    self.merchant_id,
                    actor,
                    "proposal.stopped",
                    order_id=order.id if order else None,
                    payment_id=payment.id if payment else None,
                    proposed=action,
                    rule=decision.rule,
                    why=decision.why,
                )
            else:
                return self._propose(
                    session,
                    action,
                    actor,
                    payment=payment,
                    order=order,
                    amount=amount,
                    reason=reason,
                )
        raise Conflict(f"{decision.why}.")

    def _propose(
        self,
        session: Session,
        action: str,
        actor: str,
        *,
        payment: Payment | None = None,
        order: Order | None = None,
        amount: int = 0,
        reason: str = "",
    ) -> Approval:
        order_id = order.id if order else payment.order_id if payment else None
        same = session.scalar(
            select(Approval).where(
                Approval.merchant_id == self.merchant_id,
                Approval.action == action,
                Approval.order_id == order_id,
                Approval.payment_id == (payment.id if payment else None),
                Approval.amount == amount,
                Approval.status == "waiting",
                Approval.expires_at > now(),
            )
        )
        if same is not None:
            return same
        approval = Approval(
            id=new_id("apr"),
            merchant_id=self.merchant_id,
            action=action,
            order_id=order_id,
            payment_id=payment.id if payment else None,
            amount=amount,
            currency=payment.currency if payment else order.currency if order else "INR",
            reason=reason,
            proposed_by=actor,
            expires_at=now() + APPROVAL_LASTS,
        )
        session.add(approval)
        session.flush()
        audit.record(
            session,
            self.merchant_id,
            actor,
            f"{action}.proposed",
            order_id=order_id,
            payment_id=approval.payment_id,
            approval=approval.id,
            amount=amount,
            reason=reason,
        )
        return approval

    def decide(self, approval_id: str, yes: bool, person: str) -> Approval:
        """
        A person says yes or no. With a yes the action happens now, once, and only if the gate
        still allows it: the world may have changed since it was proposed.
        """
        with self.tx() as session:
            approval = session.scalar(
                select(Approval).where(
                    Approval.id == approval_id, Approval.merchant_id == self.merchant_id
                )
            )
            if approval is None:
                raise NotFound("There is no such proposal")
            if approval.status != "waiting" or approval.expires_at <= now():
                state = approval.status if approval.status != "waiting" else "expired"
                raise Conflict(f"This proposal is {state} already")
            approval.decided_by = person
            approval.status = "approved" if yes else "rejected"
            stopped: Decision | None = None
            if yes:
                order = self._order(session, approval.order_id) if approval.order_id else None
                payment = (
                    self._payment(session, approval.payment_id) if approval.payment_id else None
                )
                decision = decide(
                    approval.action,
                    self.facts(session, payment, order, approval.proposed_by),
                    approval.amount,
                )
                if not decision.allowed:
                    stopped = decision
                    approval.status = "stopped"
                    approval.result = decision.why
                elif approval.action == "refund" and payment:
                    session.add(
                        Refund(
                            id=_refund_id(approval),
                            merchant_id=self.merchant_id,
                            payment_id=payment.id,
                            amount=approval.amount,
                            currency=payment.currency,
                            status="requested",
                        )
                    )
            audit.record(
                session,
                self.merchant_id,
                person,
                f"{approval.action}.{approval.status}",
                order_id=approval.order_id,
                payment_id=approval.payment_id,
                approval=approval.id,
                amount=approval.amount,
                **({"rule": stopped.rule, "why": stopped.why} if stopped else {}),
            )
        return self._finish(approval) if approval.status == "approved" else approval

    def _finish(self, approval: Approval) -> Approval:
        """Do what was approved. Can be repeated after a crash: both actions have a fixed key."""
        if approval.action == "refund":
            try:
                result = self._send_refund(_refund_id(approval))
            except AnswerLost:
                result = "The answer got lost. InvarPay asks again, with the same key"
        else:
            retried = self.pay(
                approval.order_id or "", key=f"retry:{approval.id}", actor=approval.decided_by
            )
            result = f"Payment {retried.id} is {retried.status}"
        with self.tx() as session:
            approval = session.get_one(Approval, approval.id)
            approval.status, approval.result = "done", result
            return approval

    def _send_refund(self, refund_id: str) -> str:
        """Our id is the key at the gateway: asking again can never refund a second time."""
        with self.db.read() as session:
            refund = session.get_one(Refund, refund_id)
            payment = session.get_one(Payment, refund.payment_id)
        try:
            answer = self.gateway.refund(payment.gateway_payment_id or "", refund.amount, refund.id)
        except AnswerLost:
            with self.tx() as session:
                row = session.get_one(Refund, refund_id)
                if row.status == "requested":
                    row.status = "unknown"
                    audit.record(
                        session,
                        self.merchant_id,
                        "invarpay",
                        "refund.unknown",
                        order_id=payment.order_id,
                        payment_id=payment.id,
                        refund=refund_id,
                    )
            raise
        except Refused as error:
            with self.tx() as session:
                session.get_one(Refund, refund_id).status = "failed"
                audit.record(
                    session,
                    self.merchant_id,
                    "gateway",
                    "refund.refused",
                    order_id=payment.order_id,
                    payment_id=payment.id,
                    refund=refund_id,
                    why=str(error),
                )
            return f"The gateway refused: {error}"
        with self.tx() as session:
            self._apply_refund(session, answer, "answer")
        return f"Refund {answer.id} is {answer.status}"

    def _apply_refund(self, session: Session, report: GatewayRefund, source: str) -> None:
        """The only place where refunded money is booked. Every refund counts once."""
        payment = session.scalar(
            select(Payment).where(
                Payment.merchant_id == self.merchant_id,
                Payment.gateway_payment_id == report.payment_id,
            )
        )
        if payment is None:
            return
        refund = session.scalar(
            select(Refund).where(
                Refund.merchant_id == self.merchant_id,
                (Refund.gateway_refund_id == report.id) | (Refund.id == report.receipt),
            )
        )
        if refund is None:
            refund = Refund(
                id=new_id("ref"),
                merchant_id=self.merchant_id,
                payment_id=payment.id,
                amount=report.amount,
                currency=report.currency,
                status="requested",
            )
            session.add(refund)
            self._incident(
                session,
                "surprise-refund",
                payment,
                f"{money.show(report.amount, report.currency)} was refunded outside of InvarPay, "
                "for example in the dashboard of the gateway.",
                about=report.id,
                amount=report.amount,
            )
        refund.gateway_refund_id = report.id
        if refund.status == "processed":
            return
        if report.status != "processed":
            refund.status = "failed" if report.status == "failed" else "unknown"
            return
        refund.status = "processed"
        payment.refunded += report.amount
        order = payment.order
        if order is not None and payment.booked_to == ledger.SALES:
            order.status = "refunded" if payment.refunded >= payment.amount else "part refunded"
        out_of = ledger.REFUNDS if payment.booked_to == ledger.SALES else payment.booked_to
        ledger.post(
            session,
            self.merchant_id,
            f"refund:{report.id}",
            f"Refund {report.id}",
            report.currency,
            [(out_of or ledger.REFUNDS, report.amount, 0), (ledger.GATEWAY, 0, report.amount)],
            order_id=payment.order_id,
        )
        audit.record(
            session,
            self.merchant_id,
            "gateway",
            "refund.processed",
            order_id=payment.order_id,
            payment_id=payment.id,
            refund=refund.id,
            amount=report.amount,
            source=source,
        )
        if out_of == ledger.OWED and payment.refunded >= payment.amount:
            for incident in session.scalars(
                select(Incident).where(
                    Incident.payment_id == payment.id,
                    Incident.kind == "paid-twice",
                    Incident.status == "open",
                )
            ):
                incident.status, incident.closed_at = "closed", now()
                incident.closing_note = "The second payment was refunded"


def _next_check(payment: Payment) -> datetime | None:
    """Often at first, then less and less: after half of the time that has gone by since."""
    age = now() - payment.created_at
    if age > WATCH:
        return None
    after = now() + min(max(age / 2, timedelta(seconds=30)), timedelta(hours=6))
    # The moment from which on a payment that the gateway never heard of is certain to be none
    sure = payment.created_at + GRACE + timedelta(seconds=1)
    return min(after, sure) if not payment.gateway_payment_id and now() < sure else after


def _refund_id(approval: Approval) -> str:
    return "ref_" + approval.id.removeprefix("apr_")


def _without_personal_data(data: dict[str, Any]) -> dict[str, Any]:
    """Keep the event for later, without the customer's contact and card."""
    private = {"email", "contact", "card", "vpa", "wallet", "bank", "acquirer_data", "notes"}

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if k not in private}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    result: dict[str, Any] = clean(data)
    return result
