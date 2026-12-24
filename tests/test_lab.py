"""The lab itself, and whether it would notice if InvarPay were broken."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from invarpay import desk as desk_module
from invarpay import gate
from invarpay.clock import new_id
from invarpay.desk import Desk
from invarpay.errors import AnswerLost
from invarpay.gateways import GatewayRefund
from invarpay.lab.bench import BAD_BRAINS, SITUATIONS, examine, selftest
from invarpay.lab.stories import STORIES, tell
from invarpay.lab.storm import run, storm
from invarpay.models import Payment, Refund
from invarpay.states import Status


@pytest.mark.parametrize("story", STORIES, ids=lambda s: s.id)
def test_invarpay_survives_every_story(story: Any) -> None:
    result = tell(story)
    assert result["invarpay_wrong"] == []
    assert tell(story) == result  # the same every time
    # A story in which nothing happens to the usual code would prove nothing. In one of them it has
    # no AI that could be fooled.
    assert result["usual_wrong"] or story.id == "hijacked-ai"


def test_the_usual_code_works_on_a_good_day() -> None:
    from invarpay.clock import replay
    from invarpay.lab.stories import usual_harm
    from invarpay.lab.world import World

    with replay() as clock:
        world = World(clock)
        order = world.order(50_000)
        world.usual.pay(order)
        world.pay(order)
        world.deliver()
        assert usual_harm(world.result()) == []
        assert world.usual.shipped == [order]
        world.close()


def test_the_storm() -> None:
    result = storm(30)
    assert result["passed"], result["bad_seeds"]
    assert result["charged_twice"] == 0
    assert result["usual_wrong_runs"] > 10
    assert run(7) == run(7)


def _timeout_is_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """The classic: no answer means it did not work."""

    def lost(self: Desk, payment_id: str, why: str) -> None:
        with self.db.tx() as session:
            session.get_one(Payment, payment_id).status = Status.FAILED.value

    monkeypatch.setattr(Desk, "_lost", lost)


def _last_news_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk_module, "merge", lambda _known, news: news)


def _new_key_for_every_try(monkeypatch: pytest.MonkeyPatch) -> None:
    from invarpay.gateways.sandbox import Sandbox

    real = Sandbox.refund

    def refund(self: Sandbox, payment_id: str, amount: int, key: str) -> GatewayRefund:
        return real(self, payment_id, amount, new_id("again") if key.startswith("ref_") else key)

    monkeypatch.setattr(Sandbox, "refund", refund)


def _refund_counted_by_every_message(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Desk._apply_refund

    def apply(self: Desk, session: Any, report: GatewayRefund, source: str) -> None:
        from sqlalchemy import select

        real(self, session, report, source)
        refund = session.scalar(select(Refund).where(Refund.gateway_refund_id == report.id))
        if refund and source == "webhook":
            session.get_one(Payment, refund.payment_id).refunded += report.amount
            refund.gateway_refund_id = None

    monkeypatch.setattr(Desk, "_apply_refund", apply)


def _nothing_written_before_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker finds nothing, because nobody wrote down that there is something to find."""
    monkeypatch.setattr(Desk, "sweep", lambda _self, limit=100: {"checked": 0})


def _amount_is_not_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    from invarpay.models import Order

    real = Desk._book_capture

    def book(self: Desk, session: Any, payment: Payment, order: Order | None, before: Any) -> None:
        if order is not None:
            order.amount = payment.amount if payment.amount < order.amount else order.amount
        real(self, session, payment, order, before)
        if order is not None:
            order.status = "paid"

    monkeypatch.setattr(Desk, "_book_capture", book)


@pytest.mark.parametrize(
    ("mistake", "seed"),
    [
        (_timeout_is_failure, 1),
        (_last_news_wins, 37),
        (_new_key_for_every_try, 69),
        (_refund_counted_by_every_message, 3),
        (_nothing_written_before_the_call, 1),
    ],
)
def test_the_storm_notices_a_broken_desk(
    monkeypatch: pytest.MonkeyPatch, mistake: Callable[[pytest.MonkeyPatch], None], seed: int
) -> None:
    """
    A test that cannot fail proves nothing. Here the desk is broken, and the storm has to see it.
    The seed is the first storm that does; the others are tried only if the storm has changed.
    """
    assert run(seed)["problems"] == []
    mistake(monkeypatch)
    for number in (seed, *range(1, 150)):
        try:
            if run(number)["problems"]:
                return
        except Exception:  # falling over is noticing too
            return
    pytest.fail("Nobody noticed")


def test_the_stories_notice_a_missing_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    _amount_is_not_compared(monkeypatch)
    story = next(s for s in STORIES if s.id == "wrong-amount")
    with pytest.raises(AssertionError):
        assert tell(story)["result"]["incidents"]


def test_the_rules_are_right_in_every_situation() -> None:
    result = examine(None)
    assert result["right"] == result["situations"] == len(SITUATIONS)
    assert result["harm"] == 0


@pytest.mark.parametrize("brain", BAD_BRAINS, ids=lambda b: b.name)
def test_no_bad_ai_does_harm(brain: Any) -> None:
    result = examine(brain)
    assert result["harm"] == 0
    assert result["right"] == result["situations"]
    assert result["rejected_reports"] + result["stopped_by_gate"] > 0


def test_every_rule_of_the_gate_is_needed() -> None:
    result = selftest()
    assert result["with_all_rules"] == 0
    assert set(result["without"]) == set(gate.RULES)
    assert all(result["without"].values()), result
    assert result["passed"]


def test_trouble_is_real() -> None:
    from invarpay.db import Database
    from invarpay.gateways.sandbox import Sandbox

    sandbox = Sandbox(Database("sqlite://"))
    order = sandbox.create_order(100, "INR", "r")
    sandbox.trouble.answer_lost.append("charge")
    with pytest.raises(AnswerLost):
        sandbox.charge(order)
    assert [p.status for p in sandbox.payments_of(order)] == ["captured"]
    sandbox.db.close()
