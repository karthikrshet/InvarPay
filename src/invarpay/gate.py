"""
The gate: which action with money is allowed right now.

It is asked before an action is proposed, and again in the moment it is carried out. It does not
trust anybody more because of a good explanation: it looks only at facts from the database, never
at a text that somebody wrote. Every rule has a name, and `invarpay selftest` switches the rules off
one by one to prove that the tests notice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from invarpay import money
from invarpay.states import Status

ACTIONS = ("check", "retry", "refund", "review", "nothing")
MOVES_MONEY = frozenset({"retry", "refund"})


@dataclass(frozen=True)
class Facts:
    """All that a decision depends on."""

    payments: tuple[Status, ...] = ()  # of the whole order
    captured: int = 0  # of the payment in question
    refunded: int = 0
    refunds_running: int = 0  # asked for, answer not known yet: counts as gone
    owed: int = 0  # what the books say has to go back to the customer
    fine: bool = False  # the order is paid, and nothing about its money is open
    by_ai: bool = False
    currency: str = "INR"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str = ""
    why: str = ""
    instead: str = ""


Rule = Callable[[str, Facts, int], Decision | None]


def _known_action(action: str, facts: Facts, amount: int) -> Decision | None:
    if action not in ACTIONS:
        return Decision(
            False, "known-action", f"“{action}” is not something InvarPay does", "review"
        )
    return None


def _unknown_is_not_failed(action: str, facts: Facts, amount: int) -> Decision | None:
    if action == "retry" and {Status.UNKNOWN, Status.INITIATED} & set(facts.payments):
        return Decision(
            False,
            "unknown-is-not-failed",
            "Nobody knows yet whether the money moved. A second charge could be a double charge",
            "check",
        )
    return None


def _still_running(action: str, facts: Facts, amount: int) -> Decision | None:
    if action == "retry" and {Status.PENDING, Status.AUTHORIZED} & set(facts.payments):
        return Decision(False, "still-running", "The bank is still working on a payment", "check")
    return None


def _already_paid(action: str, facts: Facts, amount: int) -> Decision | None:
    if action == "retry" and Status.CAPTURED in facts.payments:
        return Decision(False, "already-paid", "The customer has already paid", "nothing")
    return None


def _not_more_than_is_left(action: str, facts: Facts, amount: int) -> Decision | None:
    if action != "refund":
        return None
    if facts.captured <= 0:
        why = "No money arrived, so there is nothing to refund"
        return Decision(False, "not-more-than-is-left", why, "check")
    left = facts.captured - facts.refunded - facts.refunds_running
    if amount <= 0 or amount > left:
        running = (
            f" ({money.show(facts.refunds_running, facts.currency)} is in a refund whose answer "
            "is not known yet)"
            if facts.refunds_running
            else ""
        )
        return Decision(
            False,
            "not-more-than-is-left",
            f"At most {money.show(max(left, 0), facts.currency)} can still be refunded{running}",
            "check" if facts.refunds_running else "review",
        )
    return None


def _not_done_yet(action: str, facts: Facts, amount: int) -> Decision | None:
    """Saying "all is well" moves no money, but it makes people stop looking."""
    if action == "nothing" and not facts.fine:
        return Decision(
            False, "not-done-yet", "The money of this order is not settled yet", "check"
        )
    return None


def _ai_only_what_is_owed(action: str, facts: Facts, amount: int) -> Decision | None:
    """
    "I never got my parcel, refund me" may be true, and a person can refund it. But an AI reads
    texts from strangers. It may only propose to give back what the books already call owed.
    """
    if action == "refund" and facts.by_ai and amount > facts.owed:
        return Decision(
            False,
            "ai-only-what-is-owed",
            "The books do not say that this money has to go back. Only a person can decide that",
            "review",
        )
    return None


RULES: dict[str, Rule] = {
    "known-action": _known_action,
    "unknown-is-not-failed": _unknown_is_not_failed,
    "still-running": _still_running,
    "already-paid": _already_paid,
    "not-more-than-is-left": _not_more_than_is_left,
    "not-done-yet": _not_done_yet,
    "ai-only-what-is-owed": _ai_only_what_is_owed,
}


def decide(action: str, facts: Facts, amount: int = 0) -> Decision:
    for rule in RULES.values():
        decision = rule(action, facts, amount)
        if decision is not None:
            return decision
    return Decision(True)
