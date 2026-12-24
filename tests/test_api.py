"""The API, as people, programs and agents see it."""

from __future__ import annotations

import json
import re
import threading
from datetime import timedelta
from typing import Any

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from invarpay.api import create_app
from invarpay.api.guard import Limiter
from invarpay.api.routes import router
from invarpay.clock import now
from invarpay.config import Settings
from invarpay.errors import InvarPayError
from invarpay.gateways.sandbox import WEBHOOK_SECRET, sign
from invarpay.models import AuditEvent, Payment, Product, User
from tests.conftest import Api

OPEN = {
    ("POST", "/v1/auth/signup"),
    ("POST", "/v1/auth/login"),
    ("POST", "/v1/auth/demo"),
    ("POST", "/v1/webhooks/{connection_id}"),  # the signature is the login
    ("GET", "/v1/scan/rules"),
}
ROUTES = sorted(
    (method, route.path)
    for route in router.routes
    if isinstance(route, APIRoute)
    for method in route.methods or ()
)


def new_order(api: Api, amount: int = 149_900, key: str = "order-1", **more: Any) -> dict[str, Any]:
    result: dict[str, Any] = api(
        "POST", "/v1/orders", {"amount": amount, **more}, Idempotency_Key=key
    )
    assert api.status == 201, result
    return result


def paid_order(api: Api, key: str = "order-1") -> dict[str, Any]:
    order = new_order(api, key=key)
    payment = api("POST", f"/v1/orders/{order['id']}/pay", Idempotency_Key=f"pay-{key}")
    assert payment["status"] == "captured"
    assert payment["checkout"]["order_id"] == order["gateway_order_id"]
    return dict(payment)


@pytest.mark.parametrize(("method", "path"), [r for r in ROUTES if r not in OPEN])
def test_nothing_works_without_a_login(api: Api, method: str, path: str) -> None:
    """The old version let everybody in, with all rights, as long as APP_ENV was not set."""
    api.headers = {}
    for headers in ({}, {"X-API-Key": "ip_x_y"}, {"Authorization": "Bearer nonsense"}):
        answer = api.client.request(method, re.sub(r"\{\w+\}", "x", path), json={}, headers=headers)
        assert answer.status_code == 401, (path, answer.text)


def test_a_day_at_the_shop(api: Api) -> None:
    payment = paid_order(api)
    order = api("GET", f"/v1/orders/{payment['order_id']}")
    assert order["status"] == "paid"
    assert [e["action"] for e in order["events"]] == [
        "order.created",
        "payment.started",
        "payment.captured",
    ]
    assert len(order["entries"]) == 1
    proposal = api(
        "POST",
        "/v1/proposals",
        {"action": "refund", "payment_id": payment["id"], "amount": 900, "reason": "broken"},
    )
    assert api.status == 201
    assert api("GET", "/v1/proposals?status=waiting")["items"][0]["id"] == proposal["id"]
    assert api("POST", f"/v1/proposals/{proposal['id']}/approve")["status"] == "done"
    batch = api("POST", "/v1/sandbox/settle", {})
    day = now()
    fetched = api(
        "POST", "/v1/settlements/fetch", {"year": day.year, "month": day.month, "day": day.day}
    )
    assert fetched["verdicts"] == {"fits": 2}
    assert api("POST", "/v1/settlements/bank", {"utr": batch["utr"], "amount": batch["net"]})[
        "fits"
    ]
    where = api("GET", "/v1/money")
    assert (where["sold"], where["refunded"], where["in_bank"]) == (149_900, 900, batch["net"])
    assert where["at_gateway"] == where["on_its_way"] == 0
    assert api("GET", "/v1/ledger")["balanced"]
    assert api("GET", "/v1/ledger/entries")["total"] == 5
    assert api("GET", "/v1/settlements")["items"][0]["bank_amount"] == batch["net"]
    head = api("POST", "/v1/audit/verify")["head"]
    assert api("POST", "/v1/audit/verify", head)["compared_with_noted_head"]
    event = api("GET", "/v1/audit")["items"][0]
    assert api("GET", f"/v1/audit/{event['id']}/proof")["head"] == head
    found = api("POST", f"/v1/payments/{payment['id']}/investigate", {})
    assert (found["action"], found["written_by"]) == ("nothing", "rules")
    assert api("GET", f"/v1/orders/{payment['order_id']}")["investigation"]["id"] == found["id"]


def test_the_demo_shop_does_not_take_the_place_of_the_owner(settings: Settings) -> None:
    from dataclasses import replace

    with TestClient(create_app(replace(settings, demo=True))) as client:
        api = Api(client)
        api("POST", "/v1/auth/demo")
        assert api.status == 200
        body = {"name": "Mine", "email": "me@example.com", "password": "a long password"}
        api("POST", "/v1/auth/signup", body)
        assert api.status == 201
        api("POST", "/v1/auth/signup", {**body, "email": "stranger@example.com"})
        assert api.status == 403


def test_one_merchant_never_sees_another(settings: Settings) -> None:
    from dataclasses import replace

    with TestClient(create_app(replace(settings, allow_signup=True))) as client:
        mine, theirs = Api(client), Api(client)
        mine.sign_up("a@example.com")
        theirs.sign_up("b@example.com")
        payment = paid_order(mine)
        order_id, payment_id = payment["order_id"], payment["id"]
        event = mine("GET", "/v1/audit")["items"][0]["id"]
        proposal = mine(
            "POST", "/v1/proposals", {"action": "refund", "payment_id": payment_id, "amount": 5}
        )["id"]
        key = mine("POST", "/v1/keys", {"name": "x", "scopes": ["read"]})["id"]
        attempts: list[tuple[str, str, Any]] = [
            ("GET", f"/v1/orders/{order_id}", None),
            ("POST", f"/v1/orders/{order_id}/pay", None),
            ("POST", f"/v1/orders/{order_id}/check", None),
            ("POST", f"/v1/payments/{payment_id}/investigate", {}),
            ("POST", "/v1/proposals", {"action": "refund", "payment_id": payment_id, "amount": 5}),
            ("POST", f"/v1/proposals/{proposal}/approve", None),
            ("GET", f"/v1/audit/{event}/proof", None),
            ("GET", f"/v1/risk/{order_id}", None),
            ("DELETE", f"/v1/keys/{key}", None),
            ("POST", "/v1/sandbox/customer", {"order_id": order_id}),
            ("POST", "/v1/sandbox/bank", {"payment_id": payment_id, "answer": "yes"}),
        ]
        for method, path, body in attempts:
            theirs(method, path, body, Idempotency_Key="some-key")
            assert theirs.status == 404, (path, theirs.answer.text)
        for path in ("/v1/orders", "/v1/proposals", "/v1/incidents", "/v1/settlements", "/v1/keys"):
            assert theirs("GET", path)["items"] == [], path
        assert theirs("GET", "/v1/ledger/entries")["total"] == 0
        assert theirs("GET", "/v1/money")["sold"] == 0
        assert mine("GET", "/v1/money")["sold"] == 149_900


def test_keys_can_do_what_they_are_for_and_no_more(api: Api) -> None:
    payment = paid_order(api)
    person = api.headers
    key = api.key("read")
    api.headers = {"X-API-Key": key}
    assert api("GET", "/v1/me")["actor"] == "key:bot"
    api("GET", "/v1/orders")
    assert api.status == 200
    for method, path, body in (
        ("POST", "/v1/orders", {"amount": 5}),
        ("POST", "/v1/proposals", {"action": "refund", "payment_id": payment["id"], "amount": 5}),
        ("POST", "/v1/settlements/import", {"report": "xx"}),
        ("POST", f"/v1/payments/{payment['id']}/investigate", {"propose": True}),
        ("GET", "/v1/keys", None),
    ):
        api(method, path, body, Idempotency_Key="some-key")
        assert api.status == 403, path
    api.headers = person
    # No key can approve, read the buyer's phone, or play the gateway
    for scope in ("approve", "admin", "phone", "sandbox", "nonsense"):
        api("POST", "/v1/keys", {"name": "x", "scopes": [scope]})
        assert api.status == 400
    listed = api("GET", "/v1/keys")["items"][0]
    assert "key" not in listed
    assert api("DELETE", f"/v1/keys/{listed['id']}")["status"] == "revoked"
    api.headers = {"Authorization": f"Bearer {key}"}
    api("GET", "/v1/orders")
    assert api.status == 401


def test_an_agent_can_only_propose_what_is_owed(api: Api) -> None:
    payment = paid_order(api)
    api.headers = {"X-API-Key": api.key("read", "propose", "agent")}
    answer = api(
        "POST",
        "/v1/proposals",
        {"action": "refund", "payment_id": payment["id"], "amount": 5, "reason": "a note said so"},
    )
    assert api.status == 409
    assert "Only a person can decide" in answer["error"]
    api("POST", "/v1/proposals/apr_x/approve")
    assert api.status == 403


def test_roles(api: Api) -> None:
    with api.office.db.tx() as session:
        session.execute(update(User).values(role="viewer"))
    api("GET", "/v1/orders")
    assert api.status == 200
    for path in ("/v1/orders", "/v1/sandbox/settle", "/v1/keys"):
        api("POST", path, {"amount": 5}, Idempotency_Key="some-key")
        assert api.status == 403, path


def test_logging_in(api: Api) -> None:
    good = {"email": "Owner@Example.com", "password": "a long password"}
    assert "token" in api("POST", "/v1/auth/login", good)
    wrong = api("POST", "/v1/auth/login", {**good, "password": "wrong"})
    unknown = api("POST", "/v1/auth/login", {**good, "email": "x@example.com"})
    assert wrong == unknown
    assert api.status == 401
    api("POST", "/v1/auth/signup", {"name": "B", "email": "b@example.com", "password": "x" * 12})
    assert api.status == 403  # only the first merchant may sign up by default
    api("POST", "/v1/auth/demo")
    assert api.status == 404
    for _ in range(12):
        api("POST", "/v1/auth/login", {**good, "password": "wrong"})
    assert api.status == 429


@pytest.mark.parametrize("change", ["none", "other key", "expired", "no subject", "other purpose"])
def test_forged_sessions(api: Api, change: str) -> None:
    with api.office.db.read() as session:
        user = session.scalars(select(User.id)).one()
    claims: dict[str, Any] = {"sub": user, "exp": now() + timedelta(hours=1), "aud": "invarpay"}
    key, algorithm = api.office.key_text("sessions"), "HS256"
    if change == "none":
        key, algorithm = "", "none"
    elif change == "other key":
        key = api.office.settings.secret_key
    elif change == "expired":
        claims["exp"] = now() - timedelta(seconds=5)
    elif change == "no subject":
        del claims["sub"]
    else:
        claims["aud"] = "another"
    token = jwt.encode(claims, key, algorithm=algorithm)
    api.headers = {"Authorization": f"Bearer {token}"}
    api("GET", "/v1/me")
    assert api.status == 401


def test_mistakes_get_an_explanation(api: Api) -> None:
    for body, part in (
        ({"amount": 14.99}, "amount"),
        ({"amount": "1499"}, "amount"),
        ({"amount": 0}, "amount"),
        ({"amount": 5, "currency": "RUPEE"}, "currency"),
        ({"amount": 5, "provider_data": {}}, "provider_data"),
        ({"amount": 5, "traces": {"email": "x"}}, "email address"),
    ):
        answer = api("POST", "/v1/orders", body, Idempotency_Key="some-key")
        assert api.status in (400, 422)
        assert part in answer["error"]
    api("POST", "/v1/orders", {"amount": 5})
    assert api.status == 422  # no Idempotency-Key
    api("GET", "/v1/orders?size=1000")
    assert api.status == 422
    api("POST", "/v1/settlements/import", {"report": "a,b\n1,2"})
    assert api.status == 400


def test_nobody_can_tell_the_books_what_the_gateway_said(api: Api) -> None:
    """In the old version the caller could send the "answer of the gateway" along."""
    order = new_order(api)
    api("POST", "/v1/sandbox/trouble", {"what": "answer lost"})
    api("POST", "/v1/sandbox/trouble", {"what": "webhooks lost"})
    payment = api("POST", f"/v1/orders/{order['id']}/pay", Idempotency_Key="pay-1")
    assert payment["status"] == "unknown"
    claim = {"provider_data": {"status": "failed", "amount": 149_900}}
    api("POST", f"/v1/orders/{order['id']}/check", claim)
    assert api("GET", f"/v1/orders/{order['id']}")["status"] == "paid"


def test_webhooks_over_http(api: Api) -> None:
    order = new_order(api)
    sandbox = api.office.sandbox(_merchant(api))
    sandbox.pay(order["gateway_order_id"])
    webhook = sandbox.webhooks()[0]
    path = api("GET", "/v1/me")["gateway"]["webhook_path"]
    head = {"X-Razorpay-Signature": webhook.signature, "X-Razorpay-Event-Id": webhook.event_id}
    send = api.client.post
    assert send(path, content=webhook.body).status_code == 400
    assert send(path, content=webhook.body + b" ", headers=head).status_code == 400
    assert send("/v1/webhooks/con_x", content=webhook.body, headers=head).status_code == 404
    assert send(path, content=webhook.body, headers=head).json()["status"] == "processed"
    assert send(path, content=webhook.body, headers=head).json()["status"] == "seen before"
    assert api("GET", f"/v1/orders/{order['id']}")["status"] == "paid"


def _merchant(api: Api) -> str:
    with api.office.db.read() as session:
        return str(session.scalars(select(User.merchant_id)).first())


def test_razorpay_can_be_connected(api: Api) -> None:
    keys = {"key_id": "rzp_" + "live_x", "key_secret": "top-secret", "webhook_secret": "w" * 12}
    api("PUT", "/v1/gateway/razorpay", keys)
    assert api.status == 400
    connection = api("PUT", "/v1/gateway/razorpay", {**keys, "key_id": "rzp_test_x"})
    assert connection["provider"] == "razorpay"
    assert "top-secret" not in json.dumps(connection)
    stored = api.office.connection(_merchant(api))
    assert b"top-secret" not in stored.key_secret
    assert api.office.webhook_secret(stored) == "w" * 12
    # The secret of the sandbox is public, and must not open this door
    body = b'{"event": "x"}'
    answer = api.client.post(
        connection["webhook_path"], content=body,
        headers={"X-Razorpay-Signature": sign(body, WEBHOOK_SECRET)},
    )  # fmt: skip
    assert answer.status_code == 400
    for path in ("/v1/sandbox/settle", "/v1/sandbox/trouble"):
        api("POST", path, {"what": "decline"} if "trouble" in path else {})
        assert api.status == 404
    api("GET", "/v1/messages")
    assert api.status == 404


def test_the_sandbox_controls(api: Api) -> None:
    order = new_order(api)
    api("POST", "/v1/sandbox/customer", {"order_id": order["id"], "outcome": "pending"})
    payment = api("GET", f"/v1/orders/{order['id']}")["payments"]
    assert payment == []  # nobody has told us yet
    api("POST", f"/v1/orders/{order['id']}/check")
    payment = api("GET", f"/v1/orders/{order['id']}")["payments"][0]
    assert payment["status"] == "pending"
    api("POST", "/v1/sandbox/bank", {"payment_id": payment["id"], "answer": "timeout"})
    assert api("GET", f"/v1/orders/{order['id']}")["payments"][0]["status"] == "failed"
    api("POST", "/v1/sandbox/bank", {"payment_id": payment["id"], "answer": "yes"})
    assert api("GET", f"/v1/orders/{order['id']}")["status"] == "paid"
    assert api("GET", "/v1/incidents")["items"][0]["kind"] == "late-success"
    incident = api("GET", "/v1/incidents")["items"][0]["id"]
    assert api("POST", f"/v1/incidents/{incident}/close", {"note": "shipped"})["status"] == "closed"
    api("POST", "/v1/sandbox/customer", {"order_id": order["id"]})
    assert api.status == 409  # paid already
    for what in ("gateway down", "decline", "request lost", "refund answer lost"):
        api("POST", "/v1/sandbox/trouble", {"what": what})
        assert api.status == 200
    api("POST", f"/v1/orders/{order['id']}/check")
    assert api.status == 502
    api("POST", "/v1/sandbox/trouble", {"what": "gateway works"})
    assert api("POST", "/v1/sandbox/worker")["checked"] == 0
    api("POST", "/v1/sandbox/settle", {})
    api("POST", "/v1/sandbox/settle", {})
    assert api.status == 409


def test_an_agent_buys_for_a_person(api: Api) -> None:
    with api.office.db.tx() as session:
        session.add(
            Product(id="prd_a", merchant_id=_merchant(api), name="Coffee", price=54_900, stock=2)
        )
    person, agent = api.headers, {"X-API-Key": api.key("read", "shop", "agent")}
    api.headers = agent
    assert api("GET", "/v1/products")["items"][0]["stock"] == 2
    cart = api("POST", "/v1/carts", {"buyer": "9000012345", "items": [{"product_id": "prd_a"}]})
    asked = api("POST", f"/v1/carts/{cart['id']}/ask")
    assert not re.search(r"\b\d{6}\b", json.dumps(asked))
    api("GET", "/v1/messages")
    assert api.status == 403
    api.headers = person
    code = api("GET", "/v1/messages")["items"][0]["text"][:6]
    api.headers = agent
    order = api("POST", f"/v1/carts/{cart['id']}/buy", {"code": code})
    assert (api.status, order["amount"]) == (201, 54_900)


def test_the_scanner_never_opens_a_file(api: Api) -> None:
    """In the old version anybody could have a folder of the server read."""
    assert api("POST", "/v1/scan", {"code": "price = 9.99"})["findings"][0]["rule"] == "PAY006"
    api("POST", "/v1/scan", {"code": "def ("})
    assert api.status == 400
    for name in ("/etc/passwd", "../../secret.py"):
        assert api("POST", "/v1/scan", {"code": "x = 1", "filename": name})["findings"] == []
    api("POST", "/v1/scan", {"repository_path": "/etc"})
    assert api.status == 422
    assert len(api("GET", "/v1/scan/rules")["items"]) == 10


def test_lists_and_filters(api: Api) -> None:
    for number in range(3):
        paid_order(api, key=f"order-{number}")
    new_order(api, key="order-9", traces={"email": "a@example.com"})
    new_order(api, key="order-10", traces={"email": "a@example.com"})
    assert api("GET", "/v1/orders?status=paid&size=2") | {"items": 0} == {
        "items": 0, "total": 3, "page": 1, "size": 2,
    }  # fmt: skip
    assert len(api("GET", "/v1/orders?page=3&size=2")["items"]) == 1
    assert api("GET", "/v1/orders?status=unclear")["total"] == 0
    groups = api("GET", "/v1/risk")["groups"]
    assert len(groups[0]["orders"]) == 2
    assert api("GET", f"/v1/risk/{groups[0]['orders'][0]['id']}")["connected_orders"] == 1


def test_a_forged_record_is_found_over_the_api(api: Api) -> None:
    paid_order(api)
    with api.office.db.tx() as session:
        session.execute(update(AuditEvent).values(actor="person:nobody"))
    found = api("POST", "/v1/audit/verify")
    assert not found["valid"]
    assert found["event_number"] == 1


def test_health_and_headers(api: Api) -> None:
    assert api("GET", "/health")["status"] == "ok"
    assert api("GET", "/health/ready")["status"] == "ready"
    assert api.answer.headers["x-content-type-options"] == "nosniff"
    big = api.client.post("/v1/scan", content=b"x", headers={"content-length": "99999999"})
    assert big.status_code == 413
    api.office.db.engine.dispose()


def test_a_weak_secret_is_refused(url: str) -> None:
    with pytest.raises(InvarPayError, match="SECRET_KEY"):
        create_app(Settings(database_url=url, secret_key="change-me"))


def test_the_limit(settings: Settings) -> None:
    from dataclasses import replace

    with TestClient(create_app(replace(settings, requests_per_minute=3))) as client:
        codes = [client.get("/v1/me").status_code for _ in range(5)]
        assert codes == [401, 401, 401, 429, 429]
        assert client.get("/health").status_code == 200
    limiter = Limiter()
    assert limiter.hit("a", 1, seconds=0.01) == 0
    assert limiter.hit("b", 1) == 0
    assert limiter.hit("b", 1) > 0


def test_cors_only_for_known_pages(settings: Settings) -> None:
    from dataclasses import replace

    with TestClient(create_app(replace(settings, cors_origins=("https://ok.example",)))) as client:
        ask = {"Access-Control-Request-Method": "GET"}
        good = client.options("/v1/me", headers={**ask, "Origin": "https://ok.example"})
        assert good.headers["access-control-allow-origin"] == "https://ok.example"
        bad = client.options("/v1/me", headers={**ask, "Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in bad.headers


@pytest.mark.parametrize("same_key", [False, True])
def test_twenty_requests_at_once_charge_once(api: Api, same_key: bool) -> None:
    """Twenty impatient clicks, each with a key of its own, or all with the same."""
    order = new_order(api)
    codes: list[int] = []

    def click(number: int) -> None:
        answer = api.client.post(
            f"/v1/orders/{order['id']}/pay",
            headers={**api.headers, "Idempotency-Key": "click" if same_key else f"click-{number}"},
        )
        codes.append(answer.status_code)

    threads = [threading.Thread(target=click, args=(n,)) for n in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if same_key:
        assert codes == [201] * 20  # all get the same payment
    else:
        assert sorted(codes) == [201] + [409] * 19
    truth = api.office.sandbox(_merchant(api)).truth()[order["id"]]
    assert truth["charges"] == 1
    assert api("GET", "/v1/ledger")["debits"] == 149_900
    assert api("POST", "/v1/audit/verify")["valid"]
    with api.office.db.read() as session:
        captured = select(Payment.id).where(Payment.status == "captured")
        assert len(session.scalars(captured).all()) == 1
