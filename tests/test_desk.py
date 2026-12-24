"""Orders, payments, webhooks and refunds."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from invarpay import ledger
from invarpay.errors import BadSignature, Conflict, InvarPayError, NotFound, Unbalanced
from invarpay.gateways.sandbox import WEBHOOK_SECRET, sign
from invarpay.lab.world import World, forge
from invarpay.models import AuditEvent, Delivery, Entry, Incident, Payment, Refund

SHOP = "key:shop"
PRICE = 149_900


def balances(w: World) -> dict[str, int]:
    with w.desk.db.read() as session:
        return ledger.balances(session, w.desk.merchant_id)


def kinds(w: World) -> list[str]:
    return [i.kind for i in w.incidents()]


def test_a_good_day(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    assert payment.status == "captured"
    assert world.desk.order(order).status == "paid"
    world.deliver(times=3)
    assert balances(world)[ledger.GATEWAY] == PRICE
    assert balances(world)[ledger.SALES] == -PRICE
    assert not world.broken_rules()


def test_the_same_key_gives_the_same_thing(world: World) -> None:
    first = world.desk.create_order(500, key="same", actor=SHOP)
    assert world.desk.create_order(500, key="same", actor=SHOP).id == first.id
    with pytest.raises(Conflict, match="different amount"):
        world.desk.create_order(501, key="same", actor=SHOP)
    payment = world.desk.pay(first.id, key="pay-key", actor=SHOP)
    assert world.desk.pay(first.id, key="pay-key", actor=SHOP).id == payment.id
    other = world.desk.create_order(500, key="other", actor=SHOP)
    with pytest.raises(Conflict, match="another order"):
        world.desk.pay(other.id, key="pay-key", actor=SHOP)
    assert world.gateway.truth()[first.id]["charges"] == 1


def test_a_lost_answer_is_unknown_and_blocks_a_second_charge(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.answer_lost.append("charge")
    payment = world.desk.pay(order, key="first", actor=SHOP)
    assert payment.status == "unknown"
    # The second try asks the gateway first, and learns that the money is there
    with pytest.raises(Conflict, match="already paid"):
        world.desk.pay(order, key="second", actor=SHOP)
    assert world.gateway.truth()[order]["charges"] == 1
    assert world.desk.order(order).status == "paid"


def test_without_the_gateway_nobody_guesses(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.answer_lost.append("charge")
    world.desk.pay(order, key="first", actor=SHOP)
    world.gateway.trouble.down = True
    with pytest.raises(InvarPayError, match="does not answer"):
        world.desk.pay(order, key="second", actor=SHOP)
    assert world.desk.order(order).payments[0].status == "unknown"
    world.wait(30)
    world.gateway.trouble.down = False
    world.wait(120)
    assert world.desk.order(order).status == "paid"


def test_a_lost_request_is_believed_only_after_a_while(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.request_lost.append("charge")
    world.desk.pay(order, key="first", actor=SHOP)
    assert world.desk.check(order, SHOP)["certain"] is False
    with pytest.raises(Conflict, match="Nobody knows"):
        world.desk.pay(order, key="second", actor=SHOP)
    world.wait(20)
    first = world.desk.order(order).payments[0]
    assert (first.status, first.error) == ("failed", "It never reached the gateway")
    assert world.desk.pay(order, key="third", actor=SHOP).status == "captured"


def test_a_declined_payment_can_be_tried_again(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.decline = 1
    assert world.desk.pay(order, key="first", actor=SHOP).status == "failed"
    assert world.desk.pay(order, key="second", actor=SHOP).status == "captured"
    assert not world.broken_rules()


def test_a_crash_after_the_charge_leaves_a_trace(world: World) -> None:
    order = world.order(PRICE)
    world.crash_after("_news")
    assert world.pay(order) is None
    assert world.desk.order(order).payments[0].status == "initiated"
    world.wait(2)
    assert world.desk.order(order).status == "paid"
    assert world.gateway.truth()[order]["charges"] == 1


def test_a_crash_after_the_approval_is_finished_by_the_worker(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    proposal = world.desk.propose("refund", "person:a", payment_id=payment.id, amount=100)
    world.crash_after("_finish")
    world.approve_everything()
    assert world.gateway.truth()[order]["refunded"] == 0
    world.wait(2)
    assert world.gateway.truth()[order]["refunded"] == 100
    assert world.desk.payment(payment.id).refunded == 100
    with pytest.raises(Conflict, match="done already"):
        world.desk.decide(proposal.id, True, "person:a")


def test_webhooks_are_checked_before_they_are_read(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page)
    real = world.gateway.webhooks()[0]
    for signature in ("", "0" * 64, real.signature[:-1] + "x", "ü"):
        with pytest.raises(BadSignature):
            world.desk.webhook(real.body, signature, real.event_id, WEBHOOK_SECRET)
    with pytest.raises(BadSignature):
        world.desk.webhook(real.body, sign(real.body, ""), real.event_id, "")
    with pytest.raises(BadSignature):
        world.desk.webhook(real.body + b" ", real.signature, real.event_id, WEBHOOK_SECRET)
    assert not world.hand_over(forge(real, amount=1))
    assert world.desk.order(order).status == "open"
    assert world.desk.webhook(real.body, real.signature, real.event_id, WEBHOOK_SECRET) == {
        "status": "processed",
        "event_id": real.event_id,
    }
    again = world.desk.webhook(real.body, real.signature, real.event_id, WEBHOOK_SECRET)
    assert again["status"] == "seen before"


def test_a_repeated_event_with_a_new_id_does_no_harm(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page)
    real = world.gateway.webhooks()[0]
    for number in range(4):
        world.desk.webhook(real.body, real.signature, f"evt-{number}", WEBHOOK_SECRET)
    assert balances(world)[ledger.SALES] == -PRICE
    with world.desk.db.read() as session:
        assert session.scalar(select(func.count(Entry.id))) == 1
        assert session.scalar(select(func.count(Delivery.id))) == 4


@pytest.mark.parametrize(
    "body", [b"[]", b"{}", b"nonsense", b'{"event":"x","payload":{"payment":{"entity":{"id":1}}}}']
)
def test_a_signed_body_that_makes_no_sense(world: World, body: bytes) -> None:
    with pytest.raises(InvarPayError, match="cannot|can read"):
        world.desk.webhook(body, sign(body), "e", WEBHOOK_SECRET)


def test_an_event_about_something_else_is_only_noted(world: World) -> None:
    body = json.dumps({"event": "settlement.processed", "payload": {}}).encode()
    assert world.desk.webhook(body, sign(body), "e", WEBHOOK_SECRET)["status"] == "noted"


def test_personal_data_of_a_webhook_is_not_kept(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    payment = world.gateway.pay(page)
    data = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": payment.id, "order_id": page, "status": "captured",
                    "amount": PRICE, "currency": "INR", "email": "a@b.example", "contact": "98",
                    "card": {"last4": "4242"}, "vpa": "me@upi"}}},
    }  # fmt: skip
    body = json.dumps(data).encode()
    world.desk.webhook(body, sign(body), "e", WEBHOOK_SECRET)
    with world.desk.db.read() as session:
        kept = json.dumps(session.scalars(select(Delivery.body)).one())
    assert "captured" in kept
    for secret in ("a@b.example", "4242", "me@upi"):
        assert secret not in kept


def test_a_wrong_amount_is_not_a_sale(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page, amount=100)
    world.deliver()
    assert world.desk.order(order).status == "review"
    assert balances(world)[ledger.SALES] == 0
    assert balances(world)[ledger.UNEXPLAINED] == -100
    assert kinds(world) == ["wrong-amount"]


def test_money_for_an_order_that_nobody_knows(world: World) -> None:
    stranger = world.gateway.create_order(700, "INR", "made-somewhere-else")
    world.gateway.pay(stranger)
    world.deliver()
    assert kinds(world) == ["stranger"]
    assert balances(world)[ledger.UNEXPLAINED] == -700


def test_a_second_payment_belongs_to_the_customer(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.accepts_second_payment = True
    page, _ = world.open_page(order)
    world.gateway.pay(page)
    world.gateway.pay(page)
    world.deliver()
    assert balances(world)[ledger.OWED] == -PRICE
    assert balances(world)[ledger.SALES] == -PRICE
    # Nobody decides for three days. What is owed is asked for again
    world.wait(60 * 24 * 4)
    assert world.approve_everything() == 1
    world.deliver()
    assert balances(world)[ledger.OWED] == 0
    assert world.gateway.truth()[order]["kept"] == PRICE
    assert [i.status for i in world.incidents()] == ["closed"]


def test_a_late_success_is_accepted_and_explained(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    payment = world.gateway.pay(page, "pending")
    world.gateway.time_out(payment.id)
    world.deliver()
    assert world.desk.order(order).payments[0].status == "failed"
    world.gateway.bank_says_yes(payment.id)
    world.deliver(lose=True)
    world.wait(60 * 24)  # the worker keeps an eye on failed payments
    assert world.desk.order(order).status == "paid"
    assert kinds(world) == ["late-success"]


def test_refunds_with_lost_answers_happen_once(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    world.gateway.trouble.answer_lost += ["refund", "refund", "refund"]
    world.desk.propose("refund", "person:a", payment_id=payment.id, amount=50_000)
    world.approve_everything()
    with world.desk.db.read() as session:
        assert session.scalars(select(Refund.status)).one() == "unknown"
    with pytest.raises(Conflict, match="not known yet"):
        world.desk.propose("refund", "person:a", payment_id=payment.id, amount=PRICE)
    world.wait(10)
    assert world.gateway.truth()[order]["refunded"] == 50_000
    assert world.desk.order(order).status == "part refunded"
    assert balances(world)[ledger.REFUNDS] == 50_000
    world.deliver(times=2)
    assert balances(world)[ledger.REFUNDS] == 50_000


def test_a_refund_from_the_dashboard_is_found(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    world.gateway.refund(payment.gateway_payment_id or "", PRICE, "by-somebody-else")
    world.deliver()
    assert world.desk.order(order).status == "refunded"
    assert kinds(world) == ["surprise-refund"]
    assert balances(world)[ledger.GATEWAY] == 0


def test_a_proposal_is_checked_again_when_it_is_approved(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    first = world.desk.propose("refund", "person:a", payment_id=payment.id, amount=PRICE)
    second = world.desk.propose("refund", "person:b", payment_id=payment.id, amount=PRICE - 1)
    same = world.desk.propose("refund", "person:c", payment_id=payment.id, amount=PRICE)
    assert same.id == first.id
    assert world.desk.decide(first.id, True, "person:owner").status == "done"
    stopped = world.desk.decide(second.id, True, "person:owner")
    assert stopped.status == "stopped"
    assert world.gateway.truth()[order]["refunded"] == PRICE


def test_saying_no_and_waiting_too_long(world: World) -> None:
    order = world.order(PRICE)
    payment = world.desk.pay(order, key="first", actor=SHOP)
    no = world.desk.propose("refund", "person:a", payment_id=payment.id, amount=10)
    assert world.desk.decide(no.id, False, "person:owner").status == "rejected"
    late = world.desk.propose("refund", "person:a", payment_id=payment.id, amount=20)
    world.wait(60 * 24 * 4)
    with pytest.raises(Conflict, match="expired"):
        world.desk.decide(late.id, True, "person:owner")
    assert world.gateway.truth()[order]["refunded"] == 0


def test_an_approved_retry_charges_once(world: World) -> None:
    order = world.order(PRICE)
    world.gateway.trouble.decline = 1
    world.desk.pay(order, key="first", actor=SHOP)
    retry = world.desk.propose("retry", "agent:bot", order_id=order, reason="declined")
    assert "captured" in world.desk.decide(retry.id, True, "person:owner").result
    assert world.gateway.truth()[order]["charges"] == 1


def test_the_gateway_can_refuse(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page)  # paid on the page, and we have not heard of it
    world.gateway.webhooks()
    world.gateway.can_charge = True
    with world.desk.db.tx() as session:
        session.scalars(select(Payment)).one().status = "failed"
    payment = world.desk.pay(order, key="again", actor=SHOP)
    assert (payment.status, payment.error) == ("failed", "The order is already paid")
    assert world.desk.order(order).status == "paid"  # it asked at once why


def test_incidents_are_closed_with_a_reason(world: World) -> None:
    test_a_wrong_amount_is_not_a_sale(world)
    incident = world.incidents()[0]
    with pytest.raises(InvarPayError, match="how it was solved"):
        world.desk.close_incident(incident.id, " ", "person:a")
    world.desk.close_incident(incident.id, "The customer paid the rest in cash", "person:a")
    with pytest.raises(Conflict, match="closed already"):
        world.desk.close_incident(incident.id, "again", "person:a")
    with pytest.raises(NotFound):
        world.desk.close_incident("inc_nothing", "again", "person:a")


def test_things_that_do_not_exist(world: World) -> None:
    with pytest.raises(NotFound):
        world.desk.order("ord_x")
    with pytest.raises(NotFound):
        world.desk.payment("pay_x")
    with pytest.raises(NotFound):
        world.desk.decide("apr_x", True, "person:a")
    with pytest.raises(InvarPayError, match="retry or a refund"):
        world.desk.propose("payout", "person:a")
    with pytest.raises(InvarPayError, match="which payment"):
        world.desk.propose("refund", "person:a", amount=5)


def test_three_days_without_an_answer(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page, "pending")
    world.deliver()
    world.wait(2)
    world.gateway.trouble.down = True
    world.wait(60 * 24 * 5)
    assert kinds(world) == ["no-answer"]


def test_a_journal_entry_that_does_not_balance_is_never_written(world: World) -> None:
    with world.desk.db.tx() as session, pytest.raises(Unbalanced):
        ledger.post(session, "mer_lab", "x", "x", "INR", [("1020", 5, 0), ("4010", 0, 4)])
    with world.desk.db.tx() as session, pytest.raises(Unbalanced):
        ledger.post(session, "mer_lab", "x", "x", "INR", [("9999", 5, 0), ("4010", 0, 5)])
    with world.desk.db.read() as session:
        assert session.scalar(select(func.count(Entry.id))) == 0


def test_every_change_of_a_payment_is_in_the_record(world: World) -> None:
    test_a_lost_answer_is_unknown_and_blocks_a_second_charge(world)
    with world.desk.db.read() as session:
        actions = list(session.scalars(select(AuditEvent.action).order_by(AuditEvent.number)))
        assert session.scalar(select(func.count(Incident.id))) == 0
    assert actions == [
        "order.created",
        "payment.started",
        "payment.unknown",
        "payment.captured",
        "order.checked",
    ]
