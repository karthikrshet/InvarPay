"""From the evidence to a proposal."""

from __future__ import annotations

from typing import Any

from invarpay import audit, ledger, money
from invarpay.clock import new_id, now
from invarpay.desk import Desk
from invarpay.errors import InvarPayError
from invarpay.gate import MOVES_MONEY, decide
from invarpay.investigator import grounding
from invarpay.investigator.brains import Brain
from invarpay.investigator.evidence import Evidence, collect
from invarpay.investigator.grounding import Report
from invarpay.models import Investigation, Payment
from invarpay.states import Status

RULES = "rules"


def by_rules(payment: Payment, evidence: list[Evidence]) -> Report:
    """The report without a model: the same questions in the same order, every time."""
    order = payment.order
    states = {p.state for p in order.payments} if order else {payment.state}
    owed = [p for p in (order.payments if order else [payment]) if p.booked_to == ledger.OWED]
    owed = [p for p in owed if p.refunded < p.amount]
    strange = payment.booked_to == ledger.UNEXPLAINED or order is None
    amount = 0
    if states & {Status.INITIATED, Status.UNKNOWN}:
        action = "check"
        summary = (
            "Nobody knows yet whether the money moved. Ask the gateway before doing anything "
            "else: a second charge now could be a double charge."
        )
    elif states & {Status.PENDING, Status.AUTHORIZED}:
        action = "check"
        summary = "The bank has not finished. Ask again later, and do not start a second payment."
    elif owed and payment.id == owed[0].id:
        action, amount = "refund", payment.amount - payment.refunded
        summary = (
            f"The customer paid twice. {money.show(amount, payment.currency)} of this payment has "
            "to go back."
        )
    elif strange:
        action = "review"
        summary = "This money does not fit to an order. A person has to find out what it is."
    elif Status.CAPTURED in states:
        action = "nothing"
        summary = "The money arrived. There is nothing to do."
        if owed:
            action = "review"
            summary = "This payment is fine, but the customer paid this order a second time."
    else:
        action = "retry"
        summary = "Every payment of this order failed for certain. The customer can pay again."
    useful = [e for e in evidence if e.trusted and e.kind != "history"][:6]
    return Report(
        summary=summary,
        facts=[{"evidence": e.id, "claim": e.text} for e in useful],
        recommendation=action,
        refund_amount=amount,
    )


def investigate(
    desk: Desk, payment_id: str, brain: Brain | None = None, *, propose: bool = False
) -> dict[str, Any]:
    """Returns the evidence, the report, and what the gate made of it. Moves no money, ever."""
    with desk.db.read() as session:
        payment = desk._payment(session, payment_id)
        evidence = collect(session, payment)
        fallback = by_rules(payment, evidence)

    report, author, rejected = fallback, RULES, []
    if brain is not None:
        complaint = ""
        for _ in range(2):  # one chance to correct itself
            try:
                answer = grounding.read(brain.write(evidence, complaint))
                problems = grounding.check(answer, evidence)
            except (InvarPayError, ValueError) as error:
                rejected.append(str(error)[:300] or "The answer cannot be read")
                complaint = rejected[-1]
                continue
            if not problems:
                report, author = answer, brain.name
                break
            complaint = "; ".join(problems[:6])
            rejected.append(complaint)

    actor = f"ai:{author}"
    with desk.tx() as session:
        payment = desk._payment(session, payment_id)
        facts = desk.facts(session, payment, payment.order, actor)
        decision = decide(report.recommendation, facts, report.refund_amount)
        action = report.recommendation if decision.allowed else fallback.recommendation
        result: dict[str, Any] = {
            "id": new_id("inv"),
            "payment_id": payment_id,
            "written_by": author,
            "rejected_reports": rejected,
            "summary": report.summary if decision.allowed else fallback.summary,
            "facts": report.facts,
            "evidence": [e.as_dict() for e in evidence],
            "recommendation": report.recommendation,
            "refund_amount": report.refund_amount,
            "gate": {
                "allowed": decision.allowed,
                "rule": decision.rule,
                "why": decision.why,
            },
            "action": action,
            "needs_a_person": action in MOVES_MONEY or action == "review",
            "proposal_id": None,
            "at": now().isoformat(),
        }
        audit.record(
            session,
            desk.merchant_id,
            actor,
            "payment.investigated",
            order_id=payment.order_id,
            payment_id=payment_id,
            recommendation=report.recommendation,
            allowed=decision.allowed,
            result=action,
            **({"rule": decision.rule} if decision.rule else {}),
            **({"rejected_reports": len(rejected)} if rejected else {}),
        )
        if propose and decision.allowed and action in MOVES_MONEY:
            approval = desk._propose(
                session,
                action,
                actor,
                payment=payment,
                amount=report.refund_amount,
                reason=report.summary,
            )
            result["proposal_id"] = approval.id
        session.add(
            Investigation(
                id=result["id"],
                merchant_id=desk.merchant_id,
                payment_id=payment_id,
                report=result,
            )
        )
    return result
