"""
The storm: many orders, and random trouble at every step.

The stories show failures that somebody thought of. The storm mixes them in ways nobody thought of.
When it is over, the books have to agree with those of the gateway to the paisa, for every seed.
"""

from __future__ import annotations

import random
from typing import Any

from invarpay import money
from invarpay.clock import replay
from invarpay.errors import InvarPayError
from invarpay.lab.world import World
from invarpay.states import Status

TROUBLES = ("answer_lost", "request_lost")
CALLS = ("charge", "create_order", "payments_of", "refund", "refunds_of")


def _one_order(w: World, dice: random.Random, order: str, amount: int) -> None:
    w.gateway.can_charge = dice.random() < 0.6
    if dice.random() < 0.15:
        w.both(lambda g: setattr(g.trouble, "decline", 1))
    for _ in range(dice.randint(0, 2)):
        trouble, call = dice.choice(TROUBLES), dice.choice(CALLS)
        w.both(lambda g, t=trouble, c=call: getattr(g.trouble, t).append(c))  # type: ignore[misc]
    if dice.random() < 0.12:
        w.crash_after(dice.choice(("_news", "_lost", "_refused", "_apply_refund")))
    if w.gateway.can_charge:
        w.usual.pay(order)
        for _ in range(dice.randint(1, 3)):  # an impatient customer, or a program that insists
            w.pay(order)
    else:
        w.pay(order)
        page = w.desk.order(order).gateway_order_id
        try:
            other = w.usual.checkout(order)
        except InvarPayError:
            other = ""
        outcome = dice.choice(("success", "success", "success", "pending", "decline"))
        paid = amount if dice.random() < 0.95 else amount // 10 or 1
        for gateway, name in ((w.gateway, page), (w.other_gateway, other)):
            if name:
                payment = gateway.pay(name, outcome, amount=paid)
                if outcome == "pending" and dice.random() < 0.7:
                    gateway.time_out(payment.id)
                    if dice.random() < 0.6:
                        gateway.bank_says_yes(payment.id)
                elif outcome == "pending":
                    gateway.bank_says_yes(payment.id)
    w.deliver(lose=dice.random() < 0.3, times=dice.randint(1, 3), backwards=dice.random() < 0.4)
    if dice.random() < 0.3 and w.gateway.can_charge:
        w.pay(order)  # “it did not work, try again”
    if dice.random() < 0.4:
        w.wait(dice.choice((1, 5, 30)))
    done = [p for p in w.desk.order(order).payments if p.state is Status.CAPTURED]
    if done and dice.random() < 0.3:
        part = dice.randint(1, done[0].amount)
        try:
            w.desk.propose("refund", "person:support", payment_id=done[0].id, amount=part)
        except InvarPayError:
            pass
        w.approve_everything()
        w.usual.refund(order, part)


def _calm(w: World) -> None:
    """The gateway works again, the last webhooks arrive, and the worker finishes its rounds."""
    for step in ("_news", "_lost", "_refused", "_apply_refund"):
        vars(w.desk).pop(step, None)
    for gateway in (w.gateway, w.other_gateway):
        trouble = gateway.trouble
        trouble.answer_lost.clear()
        trouble.request_lost.clear()
        trouble.down, trouble.decline = False, 0
    w.deliver()
    w.wait(60)
    for _ in range(2):
        w.approve_everything()
        w.wait(60 * 9)
    w.deliver()


def run(seed: int, orders: int = 4) -> dict[str, Any]:
    with replay(seed=seed) as clock:
        w = World(clock)
        dice = random.Random(seed)
        w.gateway.trouble.accepts_second_payment = dice.random() < 0.3
        w.other_gateway.trouble.accepts_second_payment = w.gateway.trouble.accepts_second_payment
        try:
            for number in range(orders):
                amount = dice.randint(100, 500_000)
                order = w.order(amount, key=f"order-{number}")
                if dice.random() < 0.15:
                    w.both(lambda g: setattr(g.trouble, "down", True))
                _one_order(w, dice, order, amount)
                w.both(lambda g: setattr(g.trouble, "down", False))
            _calm(w)
            if dice.random() < 0.7:
                w.gateway.settle(fee_bps=dice.choice((200, 200, 290)))
                time = w.clock.time
                w.settlements.fetch(time.year, time.month, time.day, "worker")
            result = w.result()
            twice = sum(
                r["usual"]["charges"] > 1 and r["usual"]["kept"] > r["amount"]
                for r in result["orders"]
            )
            unpaid = sum(
                r["usual"]["says"] != "paid" and r["usual"]["kept"] >= r["amount"]
                for r in result["orders"]
            )
            mine = sum(r["invarpay"]["kept"] > r["amount"] for r in result["orders"])
            return {
                "seed": seed,
                "orders": orders,
                "problems": w.broken_rules(),
                "charged_twice": mine,
                "usual_charged_twice": twice,
                "usual_paid_but_open": unpaid,
                "usual_off_by": abs(result["usual_books"] - result["usual_gateway"]),
            }
        finally:
            w.close()


def storm(runs: int = 200, first_seed: int = 1) -> dict[str, Any]:
    results = [run(seed) for seed in range(first_seed, first_seed + runs)]
    bad = [r for r in results if r["problems"]]
    off = sum(r["usual_off_by"] for r in results)
    return {
        "runs": runs,
        "orders": sum(r["orders"] for r in results),
        "passed": not bad,
        "bad_seeds": [{"seed": r["seed"], "problems": r["problems"]} for r in bad],
        "charged_twice": sum(r["charged_twice"] for r in results),
        "usual_charged_twice": sum(r["usual_charged_twice"] for r in results),
        "usual_paid_but_open": sum(r["usual_paid_but_open"] for r in results),
        "usual_wrong_runs": sum(
            bool(r["usual_off_by"] or r["usual_charged_twice"] or r["usual_paid_but_open"])
            for r in results
        ),
        "usual_off_by_each": [r["usual_off_by"] for r in results],
        "usual_wrong_each": [
            bool(r["usual_off_by"] or r["usual_charged_twice"] or r["usual_paid_but_open"])
            for r in results
        ],
        "usual_off_by": off,
        "usual_off_by_text": money.show(off),
    }
