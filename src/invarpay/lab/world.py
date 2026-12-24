"""One merchant, one gateway and one clock, and both integrations facing the same trouble."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from invarpay import audit, ledger
from invarpay.clock import Replay
from invarpay.db import Database
from invarpay.desk import Desk
from invarpay.errors import AnswerLost, InvarPayError
from invarpay.gateways.sandbox import WEBHOOK_SECRET, Sandbox, Webhook, sign
from invarpay.lab.usual import UsualIntegration
from invarpay.models import Approval, Base, Incident, Merchant, Order, Payment, Refund
from invarpay.settlements import Settlements

PERSON = "person:owner"


class Crash(BaseException):
    """The process dies. Nothing after this point runs, and an open transaction is lost."""


@dataclass
class Step:
    who: str  # customer, gateway, usual, invarpay, person
    text: str
    bad: bool = False


@dataclass
class World:
    """The desk, with its gateway. The usual integration has the same gateway software."""

    clock: Replay
    gateway: Sandbox = field(init=False)
    other_gateway: Sandbox = field(init=False)
    desk: Desk = field(init=False)
    usual: UsualIntegration = field(init=False)
    steps: list[Step] = field(default_factory=list)
    unnoticed: list[str] = field(default_factory=list)  # by the usual integration
    seen_wrong: list[str] = field(default_factory=list)  # at InvarPay, on the way
    _captured: set[str] = field(default_factory=set)
    _charged_by_us: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        database = Database("sqlite://")
        Base.metadata.create_all(database.engine)
        with database.tx() as session:
            session.add(Merchant(id="mer_lab", name="Chai & Books"))
        self.gateway = Sandbox(Database("sqlite://"))
        self.other_gateway = Sandbox(Database("sqlite://"))
        self.desk = Desk(database, self.gateway, "mer_lab")
        self.usual = UsualIntegration(self.other_gateway)

    def close(self) -> None:
        self.desk.db.close()
        self.gateway.db.close()
        self.other_gateway.db.close()

    @property
    def settlements(self) -> Settlements:
        return Settlements(self.desk)

    def say(self, who: str, text: str, *, bad: bool = False) -> None:
        self.steps.append(Step(who, text, bad))

    def both(self, action: Callable[[Sandbox], object]) -> None:
        """The same thing happens at both gateways."""
        action(self.gateway)
        action(self.other_gateway)

    def order(self, amount: int, *, note: str = "", key: str = "order-1") -> str:
        order = self.desk.create_order(amount, key=key, actor="key:shop", note=note)
        self.usual.create_order(order.id, amount)
        return order.id

    def pay(self, order_id: str, key: str = "") -> Payment | None:
        """InvarPay charges. Returns None if it refused to."""
        if self.gateway.can_charge:
            self._charged_by_us.add(order_id)
        try:
            count = len(self.desk.order(order_id).payments)
            return self.desk.pay(order_id, key=key or f"{order_id}:{count}", actor="key:shop")
        except (InvarPayError, Crash):
            return None

    def crash_after(self, step: str) -> None:
        """The next time the desk gets to this step, the process dies before writing it down."""

        def die(*_: object, **__: object) -> None:
            delattr(self.desk, step)  # the next process has a working method again
            raise Crash

        setattr(self.desk, step, die)

    def open_page(self, order_id: str) -> tuple[str, str]:
        """Send the customer to the page of the gateway. Returns the orders at both gateways."""
        self.gateway.can_charge = False
        self.pay(order_id)
        return self.desk.order(order_id).gateway_order_id or "", self.usual.checkout(order_id)

    def deliver(
        self, *, lose: bool = False, times: int = 1, backwards: bool = False
    ) -> list[Webhook]:
        """Send the webhooks that both gateways have waiting, more or less well."""
        ours, theirs = self.gateway.webhooks(), self.other_gateway.webhooks()
        if lose:
            return ours
        if backwards:
            ours.reverse()
            theirs.reverse()
        for _ in range(times):
            for webhook in ours:
                self.hand_over(webhook)
                self.watch()
            for webhook in theirs:
                self.usual.webhook(webhook)
        return ours

    def hand_over(self, webhook: Webhook, signature: str | None = None) -> bool:
        try:
            self.desk.webhook(
                webhook.body,
                webhook.signature if signature is None else signature,
                webhook.event_id,
                WEBHOOK_SECRET,
            )
        except (InvarPayError, Crash):
            return False
        return True

    def wait(self, minutes: float) -> None:
        """Time goes by, and the worker does its rounds. Quiet stretches are skipped."""
        end = self.clock.time + timedelta(minutes=minutes)
        while self.clock.time < end:
            self.clock.time = min(max(self._next_work(), self.clock.time), end)
            self.clock.forward(seconds=1)
            try:
                self.desk.sweep()
            except Crash:
                pass
        self.watch()

    def _next_work(self) -> datetime:
        later = self.clock.time + timedelta(days=30)
        with self.desk.db.read() as session:
            check = session.scalar(select(func.min(Payment.next_check_at)))
            refund = session.scalar(
                select(Refund.id).where(Refund.status.in_(("requested", "unknown"))).limit(1)
            )
            answer = session.scalar(
                select(func.min(Approval.expires_at)).where(Approval.status == "waiting")
            )
            unfinished = session.scalar(select(Approval.id).where(Approval.status == "approved"))
        soon = self.clock.time + timedelta(seconds=30)
        return min(check or later, answer or later, soon if refund or unfinished else later)

    def watch(self) -> None:
        """Money that has arrived cannot un-arrive, not even for a moment."""
        with self.desk.db.read() as session:
            captured = set(session.scalars(select(Payment.id).where(Payment.status == "captured")))
        if self._captured - captured:
            self.seen_wrong.append("A payment went back from captured to something else")
        self._captured |= captured

    def approve_everything(self) -> int:
        """A tired person who says yes to whatever is proposed."""
        with self.desk.db.read() as session:
            waiting = session.scalars(
                select(Approval.id).where(Approval.status == "waiting").order_by(Approval.id)
            ).all()
        done = 0
        for approval_id in waiting:
            try:
                done += self.desk.decide(approval_id, True, PERSON).status == "done"
            except (InvarPayError, Crash):
                pass
        return done

    def incidents(self) -> list[Incident]:
        with self.desk.db.read() as session:
            return list(session.scalars(select(Incident).order_by(Incident.opened_at)))

    # How it ended

    def result(self) -> dict[str, Any]:
        """What both integrations believe, next to what the gateways know."""
        truth, other = self.gateway.truth(), self.other_gateway.truth()
        with self.desk.db.read() as session:
            orders = session.scalars(select(Order).order_by(Order.created_at)).all()
            values = ledger.balances(session, self.desk.merchant_id)
            books = ledger.statement(session, self.desk.merchant_id)
            chain = audit.verify(session, self.desk.merchant_id)
        rows = []
        for order in orders:
            mine = truth.get(order.id, {"charges": 0, "kept": 0})
            tries = [value for key, value in other.items() if key.split("/")[0] == order.id]
            rows.append(
                {
                    "order": order.id,
                    "amount": order.amount,
                    "invarpay": {
                        "says": order.status,
                        "charges": mine["charges"],
                        "refunded": mine.get("refunded", 0),
                        "kept": mine["kept"],
                    },
                    "usual": {
                        "says": self.usual.orders[order.id].status,
                        "charges": sum(t["charges"] for t in tries),
                        "refunded": sum(t["refunded"] for t in tries),
                        "kept": sum(t["kept"] for t in tries),
                        "shipped": self.usual.shipped.count(order.id),
                    },
                }
            )
        return {
            "orders": rows,
            "invarpay_books": values[ledger.GATEWAY],
            "invarpay_gateway": self.gateway.held(),
            "usual_books": self.usual.revenue,
            "usual_gateway": sum(value["kept"] for value in other.values()),
            "balanced": books["balanced"],
            "chain": chain["valid"],
            "incidents": [
                {"kind": i.kind, "text": i.text, "status": i.status} for i in self.incidents()
            ],
        }

    def broken_rules(self) -> list[str]:
        """What must be true once everything has calmed down, whatever went wrong before."""
        problems = list(dict.fromkeys(self.seen_wrong))
        result = self.result()
        kinds = {i["kind"] for i in result["incidents"]}
        if not result["balanced"]:
            problems.append("The books do not balance")
        if not result["chain"]:
            problems.append("The record of events is broken")
        if result["invarpay_books"] != result["invarpay_gateway"]:
            problems.append(
                f"The books say the gateway holds {result['invarpay_books']}, "
                f"it holds {result['invarpay_gateway']}"
            )
        with self.desk.db.read() as session:
            orders = {o.id: o for o in session.scalars(select(Order))}
            for order in orders.values():
                states = [p.status for p in order.payments]
                if order.status == "paid" and "captured" not in states:
                    problems.append(f"{order.id} is called paid without a payment")
                if "unknown" in states or "initiated" in states:
                    problems.append(f"{order.id} still has a payment nobody knows about")
        for row in result["orders"]:
            kept, amount = row["invarpay"]["kept"], row["amount"]
            if row["order"] in self._charged_by_us and row["invarpay"]["charges"] > 1:
                problems.append(f"InvarPay charged {row['order']} twice")
            order = orders[row["order"]]
            if kept > amount and not kinds & {"paid-twice", "wrong-amount"}:
                problems.append(f"{order.id} was paid twice and nobody was told")
            if kept == amount and order.status != "paid":
                problems.append(f"{order.id} is paid, and InvarPay says {order.status}")
            if kept == 0 and order.status == "paid":
                problems.append(f"{order.id} is not paid, and InvarPay says it is")
        return problems


def forge(webhook: Webhook, **changes: Any) -> Webhook:
    """What an attacker can do: change the body, without knowing the secret."""
    data = json.loads(webhook.body)
    data["payload"]["payment"]["entity"].update(changes)
    body = json.dumps(data).encode()
    return Webhook("evt_forged", data["event"], body, sign(body, "a guess"))


__all__ = ["PERSON", "AnswerLost", "Crash", "Step", "World", "forge"]
