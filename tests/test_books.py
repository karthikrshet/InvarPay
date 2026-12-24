"""Settlements, the bank, and the record of events."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import delete, select, update

from invarpay import audit, ledger
from invarpay.clock import replay
from invarpay.errors import Conflict, InvarPayError, NotFound
from invarpay.lab.world import World
from invarpay.models import AuditEvent, Line, Settlement
from invarpay.settlements import compare_files, due_date, read_report

PRICE = 149_900


def sell(w: World, count: int = 1, start: int = 0) -> list[str]:
    """Returns the ids that the gateway gave to the payments."""
    names = []
    for number in range(start, start + count):
        payment = w.pay(w.order(PRICE, key=f"order-{number}"))
        assert payment is not None
        names.append(payment.gateway_payment_id or "")
    w.deliver()
    return names


def fetch(w: World) -> dict[str, Any]:
    time = w.clock.time
    return w.settlements.fetch(time.year, time.month, time.day, "person:a")


def values(w: World) -> dict[str, int]:
    with w.desk.db.read() as session:
        return ledger.balances(session, w.desk.merchant_id)


def test_three_books_that_agree(world: World) -> None:
    sell(world, 3)
    batch = world.gateway.settle()
    assert batch is not None
    assert fetch(world) == {
        "settlements": 1,
        "rows": 3,
        "new_rows": 3,
        "verdicts": {"fits": 3},
        "problems": 0,
    }
    assert fetch(world)["new_rows"] == 0  # the same report again
    fee, tax = 3 * 2998, 3 * 540
    assert batch["net"] == 3 * PRICE - fee - tax
    done = world.settlements.bank_credit(batch["utr"], batch["net"], "person:a")
    assert done["fits"]
    now = values(world)
    assert (now[ledger.GATEWAY], now[ledger.TRANSIT], now[ledger.BANK]) == (0, 0, batch["net"])
    assert (now[ledger.FEES], now[ledger.TAX]) == (fee, tax)
    with pytest.raises(Conflict, match="confirmed already"):
        world.settlements.bank_credit(batch["utr"], batch["net"], "person:a")


def test_any_reference_number_is_not_enough(world: World) -> None:
    """The old version accepted every number and every amount, and marked everything as settled."""
    sell(world)
    with pytest.raises(NotFound, match="Import the settlement report first"):
        world.settlements.bank_credit("I-MADE-THIS-UP", 1, "person:a")
    with pytest.raises(NotFound):
        world.settlements.bank_credit(" ", 1, "person:a")
    with pytest.raises(InvarPayError, match="more than zero"):
        world.settlements.bank_credit("X", 0, "person:a")


def test_the_bank_got_less(world: World) -> None:
    sell(world)
    batch = world.gateway.settle()
    assert batch is not None
    fetch(world)
    assert world.settlements.bank_credit(batch["utr"], batch["net"] - 1, "person:a")["missing"] == 1
    assert values(world)[ledger.TRANSIT] == 1  # one paisa, and it stays visible
    assert [i.kind for i in world.incidents()] == ["bank-difference"]


def test_mistakes_of_the_gateway(world: World) -> None:
    names = sell(world, 2)
    world.gateway.settle(fee_bps=236)
    assert fetch(world)["verdicts"] == {"fee too high": 2}
    sell(world, 1, start=2)
    world.gateway.settle(again={names[0]})
    assert fetch(world)["verdicts"] == {"fits": 1, "paid out twice": 1}
    incidents = {i.kind: i for i in world.incidents()}
    assert set(incidents) == {"settlement-fee-too-high", "settlement-paid-out-twice"}
    # 0.36% of ₹1,499.00 and the GST on it, twice
    assert incidents["settlement-fee-too-high"].amount == 2 * (540 + 97)
    assert values(world)[ledger.UNEXPLAINED] == -PRICE


def test_a_payment_we_missed_is_found_through_the_settlement(world: World) -> None:
    order = world.order(PRICE)
    page, _ = world.open_page(order)
    world.gateway.pay(page)
    world.deliver(lose=True)
    world.gateway.settle()
    assert world.desk.order(order).status == "open"
    assert fetch(world)["verdicts"] == {"fits": 1}
    assert world.desk.order(order).status == "paid"


def test_refunds_and_unknown_things_in_a_report(world: World) -> None:
    names = sell(world)
    payment = world.desk.order(next(iter(world.gateway.truth()))).payments[0]
    world.desk.propose("refund", "person:a", payment_id=payment.id, amount=900)
    world.approve_everything()
    world.gateway.settle()
    assert fetch(world)["verdicts"] == {"fits": 2}
    base = {"settlement_id": "setl_x", "settlement_utr": "UTR9999", "fee": 0, "tax": 0, "debit": 0}
    report = json.dumps(
        [
            {**base, "entity_id": "pay_strange", "type": "payment", "amount": 500, "credit": 500},
            {**base, "entity_id": "rfnd_strange", "type": "refund", "amount": 50, "credit": 0,
             "debit": 50},
            {**base, "entity_id": "adj_1", "type": "adjustment", "amount": 70, "credit": 70},
            {**base, "entity_id": names[0], "type": "payment", "amount": PRICE, "credit": PRICE,
             "fee": 5000},
        ]
    )  # fmt: skip
    result = world.settlements.load(read_report(report), "person:a")
    assert result["verdicts"] == {
        "unknown payment": 1,
        "unknown refund": 1,
        "adjustment": 1,
        "does not add up": 1,
    }
    with world.desk.db.read() as session:
        assert ledger.statement(session, world.desk.merchant_id)["balanced"]


def test_the_dashboard_file_is_in_rupees_and_keeps_the_tax_apart(world: World) -> None:
    name = sell(world)[0]
    out = io.StringIO()
    table = csv.writer(out)
    table.writerow(["Entity_ID", "type", "amount", "credit", "debit", "fee", "tax", "currency",
                    "settlement_id", "settlement_utr"])  # fmt: skip
    row = [name, "payment", "1,499.00", "1463.62", "0", "29.98", "5.40", "INR", "setl_1", "UTR1234"]
    table.writerow(row)
    result = world.settlements.load(read_report("\ufeff" + out.getvalue()), "person:a")
    assert result["verdicts"] == {"fits": 1}
    assert values(world)[ledger.FEES] == 2998
    assert values(world)[ledger.TAX] == 540


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("a,b\n1,2", "columns are missing"),
        ("{not json", "not valid JSON"),
        ('{"count": 1}', "no list of items"),
        ("[1]", "Row 1 is not a row"),
        (
            '[{"entity_id":"p","type":"payment","amount":1.5,"credit":1,"debit":0,"settlement_id":"s"}]',
            "Row 1: amount is not a whole number",
        ),
        ("entity_id,type,amount,credit,debit,settlement_id\np,payment,x,1,0,s", "Row 2"),
        ("entity_id,type,amount,credit,debit,settlement_id\np,payment,1.005,1,0,s", "Row 2"),
    ],
)
def test_a_file_that_cannot_be_read_says_where(text: str, problem: str) -> None:
    with pytest.raises(InvarPayError, match=problem):
        read_report(text)


def test_a_closed_settlement_stays_closed(world: World) -> None:
    sell(world)
    batch = world.gateway.settle()
    assert batch is not None
    fetch(world)
    world.settlements.bank_credit(batch["utr"], batch["net"], "person:a")
    more = json.dumps([{"entity_id": "pay_new", "type": "payment", "amount": 5, "credit": 5,
                        "debit": 0, "settlement_id": batch["id"]}])  # fmt: skip
    with pytest.raises(Conflict, match="is closed"):
        world.settlements.load(read_report(more), "person:a")
    with world.desk.db.read() as session:
        assert session.scalars(select(Settlement.net)).one() == batch["net"]


def test_what_is_late(world: World) -> None:
    names = sell(world, 2)
    world.gateway.settle(leave_out={names[0]})
    fetch(world)
    assert world.settlements.money_map()["late"] == []
    world.wait(60 * 24 * 6)
    late = world.settlements.money_map()["late"]
    assert [row["gateway_payment_id"] for row in late] == [names[0]]


def test_weekends_do_not_count() -> None:
    friday = datetime(2026, 12, 18, 10, tzinfo=UTC)
    # Two working days after Friday is Tuesday; it is late when Tuesday is over
    assert due_date(friday, 2) == datetime(2026, 12, 23, 10, tzinfo=UTC)


def test_two_files_without_a_server() -> None:
    ours = "payment_id,amount\npay_1,1499.00\npay_2,10.00\npay_3,20.00\npay_4,30.00\n"
    head = "entity_id,type,amount,credit,debit,settlement_id\n"
    report = head + (
        "pay_1,payment,1499.00,1463.62,0,s\npay_2,payment,11.00,10.74,0,s\n"
        "pay_3,payment,20.00,18.00,0,s\npay_9,payment,5.00,4.88,0,s\n"
        "pay_1,payment,1499.00,1463.62,0,s\nrf,refund,1.00,0,1.00,s\n"
    )
    result = compare_files(ours, report)
    assert [(r["id"], r["verdict"]) for r in result["rows"]] == [
        ("pay_1", "fits"),
        ("pay_2", "wrong amount"),
        ("pay_3", "fee too high"),
        ("pay_9", "unknown payment"),
        ("pay_1", "paid out twice"),
        ("pay_4", "missing"),
    ]
    with pytest.raises(InvarPayError, match="payment_id and amount"):
        compare_files("a\n1", report)
    with pytest.raises(InvarPayError, match="Row 2"):
        compare_files("payment_id,amount\np,x", report)


@settings(max_examples=25, deadline=None)
@given(st.lists(st.integers(1, 10**9), min_size=1, max_size=5), st.integers(0, 500))
def test_a_settlement_always_balances(amounts: list[int], fee: int) -> None:
    with replay() as clock:
        world = World(clock)
        for number, amount in enumerate(amounts):
            world.pay(world.order(amount, key=f"order-{number}"))
        world.deliver()
        batch = world.gateway.settle(fee_bps=fee)
        assert batch is not None
        fetch(world)
        with world.desk.db.read() as session:
            books = ledger.statement(session, world.desk.merchant_id)
        assert books["balanced"]
        now = values(world)
        assert now[ledger.GATEWAY] == 0
        assert now[ledger.TRANSIT] == batch["net"]
        world.close()


# The record


def events(w: World) -> list[AuditEvent]:
    with w.desk.db.read() as session:
        return list(session.scalars(select(AuditEvent).order_by(AuditEvent.number)))


def verify(w: World, noted: dict[str, Any] | None = None) -> dict[str, Any]:
    with w.desk.db.read() as session:
        return audit.verify(session, w.desk.merchant_id, noted)


@pytest.mark.parametrize(
    "change",
    [
        {"details": {"amount": 1}},
        {"actor": "person:somebody-else"},
        {"action": "payment.failed"},
        {"at": datetime(2020, 1, 1, tzinfo=UTC)},
        {"order_id": None},
        {"payment_id": "pay_other"},
        {"previous": "f" * 64},
        {"hash": "0" * 64},
    ],
)
def test_every_changed_field_is_found(world: World, change: dict[str, Any]) -> None:
    sell(world, 2)
    assert verify(world)["valid"]
    row = events(world)[3]
    with world.desk.db.tx() as session:
        session.execute(update(AuditEvent).where(AuditEvent.id == row.id).values(**change))
    found = verify(world)
    assert not found["valid"]
    assert found["event_number"] in (4, 5)
    assert found["head"] is None


def test_removed_and_rewritten_events(world: World) -> None:
    sell(world, 2)
    head = verify(world)["head"]
    rows = events(world)
    with world.desk.db.tx() as session:
        session.execute(delete(AuditEvent).where(AuditEvent.id == rows[2].id))
    assert verify(world)["problem"] == "Event 3 is missing"

    # Somebody removes the end, which a chain alone cannot show
    with world.desk.db.tx() as session:
        session.execute(delete(AuditEvent).where(AuditEvent.number >= 3))
    assert verify(world)["valid"]
    assert "events were removed" in verify(world, head)["problem"]

    # Somebody computes a whole new chain
    with world.desk.db.tx() as session:
        while len(list(session.scalars(select(AuditEvent.id)))) < head["count"]:
            audit.record(session, world.desk.merchant_id, "me", "made.up")
    assert verify(world)["valid"]
    assert "was rewritten" in verify(world, head)["problem"]


def test_a_single_event_can_be_proven(world: World) -> None:
    for count in range(1, 7):
        sell(world, 1, start=count)
        rows = events(world)
        for row in rows:
            with world.desk.db.read() as session:
                proof = audit.prove(session, world.desk.merchant_id, row.id)
            assert proof is not None
            proof = json.loads(json.dumps(proof))
            assert audit.check_proof(proof)
            assert audit.check_proof(proof, proof["head"]["root"])
            assert not audit.check_proof(proof, "0" * 64)
            proof["event"]["details"]["amount"] = 1
            assert not audit.check_proof(proof)
    with world.desk.db.read() as session:
        assert audit.prove(session, world.desk.merchant_id, "ev_x") is None
    assert not audit.check_proof({"event": {}})


def test_a_changed_journal_is_found(world: World) -> None:
    sell(world, 2)
    with world.desk.db.tx() as session:
        line = session.scalars(select(Line).where(Line.debit > 0)).first()
        assert line is not None
        line.debit += 1
    with world.desk.db.read() as session:
        books = ledger.statement(session, world.desk.merchant_id)
    assert not books["balanced"]
    assert len(books["broken_entries"]) == 1
