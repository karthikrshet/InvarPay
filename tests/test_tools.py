"""The code scanner, connected orders, the shop, and the adapter for Razorpay."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from invarpay import risk
from invarpay.errors import AnswerLost, Conflict, InvarPayError, NotAllowed, NotFound, Refused
from invarpay.gateways.razorpay import Razorpay
from invarpay.lab.world import World
from invarpay.models import Cart, Message, Product, Trace
from invarpay.scan import RULES, scan_path, scan_text, to_sarif
from invarpay.shop import Shop

SRC = Path(__file__).resolve().parents[1] / "src" / "invarpay"


def rules(source: str, name: str = "code.py") -> list[str]:
    return [f.rule for f in scan_text(source, name)]


@pytest.mark.parametrize("rule", RULES.values(), ids=lambda r: r.id)
def test_every_rule_finds_its_mistake_and_leaves_good_code_alone(rule: Any) -> None:
    assert rule.id in rules(rule.bad)
    assert rules(rule.good) == []


def test_javascript() -> None:
    source = """
app.post('/webhook/razorpay', express.json(), (req, res) => {
  // if (signature === other) is only a comment
  const url = "https://example.com"; const digest =
    createHmac('sha256', secret).update(JSON.stringify(req.body)).digest('hex');
  if (digest === req.headers['x-razorpay-signature']) {
    if (req.body.event === 'payment.captured') ship(req.body);
  }
  const paise = parseInt(price * 100);
  const other = parseFloat(price) * 100;
  const fine = Math.round(parseFloat(price) * 100);
  console.log('paying', cvv);
  const key_secret = 'Zk3hT9qLw2VbN8xR';
});
"""
    found = scan_text(source, "hook.ts")
    assert [f.rule for f in found] == [
        "PAY005", "PAY004", "PAY010", "PAY006", "PAY006", "PAY009", "PAY008",
    ]  # fmt: skip
    assert "Zk3" not in json.dumps([f.as_dict() for f in found])
    assert rules("app.post('/webhook', (req, res) => ship(req.body))", "a.js") == ["PAY003"]
    assert rules("router.post('/webhooks/endpoints', createEndpoint)", "a.js") == []


def test_other_ways_to_get_it_wrong_and_right() -> None:
    call = "    x.charge(o, amount, key=k)\n"
    again = f"try:\n{call}except (Timeout, OSError):\n{call}"
    assert "PAY001" in rules(again)
    assert rules("price = 19.99") == ["PAY006"]
    assert rules("ratio = 19.99") == []
    assert rules("if signature == '': pass") == []
    assert rules('api_key = "your-key-goes-here-123"') == []
    assert rules('x = "rzp_live_AbCdEfGh1234"') == ["PAY008"]
    assert rules("def test_webhook(request):\n    request.json()\n") == []
    assert (
        rules("def webhook(raw, signature):\n    json.loads(raw)\n    check(raw, signature)") == []
    )


def test_an_exception_needs_a_reason() -> None:
    assert rules("price = 9.99  # invarpay: ignore[PAY006] shown on a poster") == []
    assert rules("# invarpay: ignore[PAY006] shown on a poster\nprice = 9.99") == []
    assert rules("price = 9.99  # invarpay: ignore[PAY006]") == ["PAY006"]
    assert rules("price = 9.99  # invarpay: ignore[PAY001] wrong rule") == ["PAY006"]


def test_folders(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("price = 9.99\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def (", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "b.js").write_text("const p = parseInt(a * 100)")
    (tmp_path / "secret.txt").write_text("price = 9.99")
    findings, count, unread = scan_path(tmp_path)
    assert [(f.path, f.line) for f in findings] == [("a.py", 1)]
    assert count == 1
    assert unread[0].startswith("broken.py")
    assert scan_path(tmp_path / "a.py")[1] == 1
    with pytest.raises(FileNotFoundError):
        scan_path(tmp_path / "nothing")
    sarif = to_sarif(findings)
    assert sarif["runs"][0]["results"][0]["ruleId"] == "PAY006"
    assert len(sarif["runs"][0]["tool"]["driver"]["rules"]) == len(RULES)


def test_invarpay_passes_its_own_scanner() -> None:
    """Except for the usual integration, which is there to be wrong."""
    findings, count, unread = scan_path(SRC)
    assert count > 30
    assert not unread
    assert {f.path for f in findings} == {"lab/usual.py"}
    assert {"PAY001", "PAY003"} <= {f.rule for f in findings}


# Connected orders


def _order(w: World, number: int, amount: int = 1000, **details: str) -> str:
    order = w.desk.create_order(amount, key=f"key-{number}", actor="key:shop")
    with w.desk.db.tx() as session:
        risk.trace(session, "secret", order, details)
    return order.id


def test_orders_are_connected_by_what_they_share(world: World) -> None:
    ring = [
        _order(world, n, email=f"x{n}@mailinator.com", phone="+91 90000 12345", device="d1",
               card=f"tok-{n}")
        for n in range(5)
    ]  # fmt: skip
    alone = _order(world, 10, email="A.nna+shop@gmail.com", device="d2")
    friend = _order(world, 11, email="anna@googlemail.com", device="d3")
    with world.desk.db.read() as session:
        graph = risk.Graph(session, "mer_lab")
        kept = json.dumps([[t.hint, t.fingerprint] for t in session.scalars(select(Trace))])
    assert sorted(graph.group(ring[0])) == sorted(ring)
    assert sorted(graph.group(alone)) == sorted([alone, friend])
    score = graph.score(ring[0])
    assert score["level"] == "high"
    assert score["connected_orders"] == 4
    texts = " ".join(r["text"] for r in score["reasons"])
    assert "One phone (***2345) was used with 5 emails" in texts
    assert "throwaway" in texts
    assert graph.score(alone)["score"] == 0
    picture = graph.picture()
    assert [len(g["orders"]) for g in picture["groups"]] == [5, 2]
    assert "9000012345" not in kept
    assert "anna@" not in kept


def test_something_that_everybody_shares_connects_nobody(world: World) -> None:
    ids = [
        _order(world, n, ip="10.0.0.1", email=f"p{n}@example.com") for n in range(risk.COMMON + 5)
    ]
    with world.desk.db.read() as session:
        graph = risk.Graph(session, "mer_lab")
    assert graph.group(ids[0]) == [ids[0]]


@pytest.mark.parametrize(
    ("kind", "value"), [("email", "nobody"), ("phone", "12"), ("card", "4111 1111 1111 1111")]
)
def test_details_that_are_refused(kind: str, value: str) -> None:
    with pytest.raises(InvarPayError):
        risk.normal(kind, value)


# The shop


@pytest.fixture
def shop(world: World) -> Shop:
    with world.desk.db.tx() as session:
        session.add(Product(id="prd_a", merchant_id="mer_lab", name="Coffee", price=500, stock=3))
        session.add(Product(id="prd_b", merchant_id="mer_lab", name="Cup", price=900, stock=1))
    return Shop(world.desk, "secret")


def _code(w: World) -> str:
    with w.desk.db.read() as session:
        text = session.scalars(select(Message.text).order_by(Message.sent_at.desc())).first()
    match = re.match(r"\d{6}", text or "")
    assert match
    return match.group()


def test_an_agent_cannot_buy_without_the_buyer(world: World, shop: Shop) -> None:
    cart = shop.fill("9000012345", [{"product_id": "prd_a", "quantity": 2}], "agent:bot")
    with pytest.raises(Conflict, match="Ask the buyer first"):
        shop.buy(cart.id, "123456", "agent:bot")
    shop.ask(cart.id, "agent:bot")
    code = _code(world)
    wrong = "000000" if code != "000000" else "111111"
    with pytest.raises(NotAllowed, match="not the code"):
        shop.buy(cart.id, wrong, "agent:bot")
    order = shop.buy(cart.id, code, "agent:bot")
    assert order.amount == 1000
    assert next(p for p in shop.products() if p.id == "prd_a").stock == 1
    with pytest.raises(Conflict, match="ordered already"):
        shop.buy(cart.id, code, "agent:bot")
    with pytest.raises(Conflict, match="ordered already"):
        shop.ask(cart.id, "agent:bot")
    with pytest.raises(Conflict, match="ordered already"):
        shop.fill("9000012345", [{"product_id": "prd_a"}], "agent:bot", cart.id)


def test_a_code_is_worth_nothing_for_another_cart(world: World, shop: Shop) -> None:
    cart = shop.fill("9000012345", [{"product_id": "prd_a"}], "agent:bot")
    shop.ask(cart.id, "agent:bot")
    code = _code(world)
    # The agent puts something else into the cart after the buyer said yes
    shop.fill("9000012345", [{"product_id": "prd_b"}], "agent:bot", cart.id)
    with pytest.raises(Conflict, match="Ask the buyer first"):
        shop.buy(cart.id, code, "agent:bot")
    with world.desk.db.tx() as session:  # even if somebody changes it behind the shop's back
        row = session.get_one(Cart, cart.id)
        row.status, row.code_hash, row.code_expires_at = "asked", cart.code_hash, None
    other = shop.fill("9000012345", [{"product_id": "prd_a"}], "agent:bot")
    shop.ask(other.id, "agent:bot")
    with pytest.raises((NotAllowed, Conflict)):
        shop.buy(other.id, code if code != _code(world) else "x", "agent:bot")
    with pytest.raises(NotAllowed, match="somebody else"):
        shop.fill("9111111111", [{"product_id": "prd_a"}], "agent:bot", cart.id)


def test_guessing_and_waiting(world: World, shop: Shop) -> None:
    cart = shop.fill("9000012345", [{"product_id": "prd_a"}], "agent:bot")
    shop.ask(cart.id, "agent:bot")
    code = _code(world)
    for number in range(5):
        guess = f"{number:06d}"
        with pytest.raises(NotAllowed):
            shop.buy(cart.id, guess if guess != code else "999999", "agent:bot")
    with pytest.raises(NotAllowed, match="Too many"):
        shop.buy(cart.id, code, "agent:bot")
    shop.ask(cart.id, "agent:bot")
    world.clock.forward(minutes=11)
    with pytest.raises(NotAllowed, match="expired"):
        shop.buy(cart.id, _code(world), "agent:bot")


def test_stock_and_prices(world: World, shop: Shop) -> None:
    with pytest.raises(Conflict, match="Only 1"):
        shop.fill("9000012345", [{"product_id": "prd_b", "quantity": 2}], "agent:bot")
    for items in (
        [],
        [{"product_id": "prd_a", "quantity": 0}],
        [{"product_id": "prd_a", "quantity": True}],
    ):
        with pytest.raises(InvarPayError):
            shop.fill("9000012345", items, "agent:bot")
    with pytest.raises(NotFound):
        shop.fill("9000012345", [{"product_id": "prd_x"}], "agent:bot")
    with pytest.raises(NotFound):
        shop.ask("cart_x", "agent:bot")
    first = shop.fill("9000012345", [{"product_id": "prd_b"}], "agent:bot")
    second = shop.fill("9000054321", [{"product_id": "prd_b"}], "agent:bot")
    shop.ask(first.id, "agent:bot")
    code = _code(world)
    shop.ask(second.id, "agent:bot")
    shop.buy(second.id, _code(world), "agent:bot")
    with pytest.raises(Conflict, match="sold in the meantime"):
        shop.buy(first.id, code, "agent:bot")
    cart = shop.fill("9000012345", [{"product_id": "prd_a"}], "agent:bot")
    shop.ask(cart.id, "agent:bot")
    with world.desk.db.tx() as session:
        session.get_one(Product, "prd_a").price = 1
    with pytest.raises(Conflict, match="price"):
        shop.buy(cart.id, _code(world), "agent:bot")


# Razorpay


def razorpay(handler: Any) -> Razorpay:
    return Razorpay("rzp_test_abc", "secret", httpx.MockTransport(handler))


def test_live_keys_are_refused() -> None:
    with pytest.raises(InvarPayError, match="test keys"):
        Razorpay("rzp_" + "live_abc", "secret")


def test_the_calls_to_razorpay() -> None:
    seen: list[httpx.Request] = []
    entity = {"id": "pay_1", "order_id": "order_1", "status": "captured", "amount": 500,
              "currency": "INR", "amount_refunded": 100, "method": "upi",
              "error_code": None}  # fmt: skip
    refund = {"id": "rfnd_1", "payment_id": "pay_1", "amount": 100, "currency": "INR",
              "status": "processed", "receipt": "ref_0123456789"}  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/v1/orders":
            return httpx.Response(200, json={"id": "order_1"})
        if path == "/v1/orders/order_1/payments":
            return httpx.Response(200, json={"items": [entity]})
        if path == "/v1/payments/pay_1/refund":
            return httpx.Response(200, json=refund)
        if path == "/v1/payments/pay_1/refunds":
            return httpx.Response(200, json={"items": [refund]})
        skip = int(request.url.params["skip"])
        return httpx.Response(200, json={"items": [{"n": 1}] * (1000 if skip == 0 else 3)})

    gateway = razorpay(handler)
    assert gateway.create_order(500, "INR", "ord_1") == "order_1"
    assert json.loads(seen[0].content) == {
        "amount": 500, "currency": "INR", "receipt": "ord_1", "unique_receipt": True,
    }  # fmt: skip
    login = base64.b64decode(seen[0].headers["authorization"].split()[1]).decode()
    assert login == "rzp_test_abc:secret"
    payment = gateway.payments_of("order_1")[0]
    assert (payment.status, payment.refunded, payment.error) == ("captured", 100, "")
    assert gateway.refund("pay_1", 100, "ref_0123456789").receipt == "ref_0123456789"
    assert seen[-1].headers["x-refund-idempotency"] == "ref_0123456789"
    assert gateway.refunds_of("pay_1")[0].amount == 100
    assert len(gateway.settlement_rows(2026, 12, 24)) == 1003
    assert seen[-1].url.params["day"] == "24"
    with pytest.raises(Refused):
        gateway.charge("order_1")


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (httpx.Response(400, json={"error": {"code": "BAD", "description": "No"}}), Refused),
        (httpx.Response(401, json={}), Refused),
        (httpx.Response(429, json={}), AnswerLost),
        (httpx.Response(500, json={"error": {}}), AnswerLost),
        (httpx.Response(502, text="<html>"), AnswerLost),
        (httpx.Response(200, text="<html>"), AnswerLost),
        (httpx.ReadTimeout("slow"), AnswerLost),
        (httpx.ConnectError("gone"), AnswerLost),
    ],
)
def test_no_is_not_the_same_as_no_answer(answer: Any, kind: type[Exception]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer  # type: ignore[no-any-return]

    with pytest.raises(kind):
        razorpay(handler).refund("pay_1", 5, "ref_0123456789")
