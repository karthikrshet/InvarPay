"""Every address of the API, under /v1."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from invarpay import audit, ledger, risk
from invarpay.api import views
from invarpay.api.guard import Caller, NotLoggedIn, TooMany, address, may, session_token
from invarpay.demo import DEMO_EMAIL
from invarpay.errors import Conflict, GatewayError, InvarPayError, NotAllowed, NotFound
from invarpay.investigator import brain_from, investigate
from invarpay.models import (
    ApiKey,
    Approval,
    AuditEvent,
    Connection,
    Entry,
    Incident,
    Investigation,
    Message,
    Order,
    Payment,
    Refund,
    Settlement,
    SettlementRow,
    User,
)
from invarpay.office import SCOPES, Office
from invarpay.scan import RULES, scan_text
from invarpay.settlements import Settlements, read_report
from invarpay.shop import Shop

router = APIRouter(prefix="/v1")
Page = Annotated[int, Query(ge=1, le=10_000)]
Size = Annotated[int, Query(ge=1, le=100)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=4, max_length=120)]


class Body(BaseModel):
    """An unknown field is a mistake of the caller, and gets an error instead of silence."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _office(request: Request) -> Office:
    office: Office = request.app.state.office
    return office


# People and keys


class SignUp(Body):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr


class LogIn(Body):
    email: str = Field(max_length=254)
    password: SecretStr


def _session(office: Office, user: User) -> dict[str, Any]:
    return {"token": session_token(office, user), "email": user.email, "role": user.role}


@router.post("/auth/signup", status_code=201, tags=["people"])
def sign_up(body: SignUp, request: Request) -> dict[str, Any]:
    """Open for the first merchant, the demo aside. After that only if ALLOW_SIGNUP is set."""
    office = _office(request)
    _slow_down(request, "signup", 5)
    with office.db.read() as session:
        others = select(User.id).where(User.email != DEMO_EMAIL).limit(1)
        first = session.scalar(others) is None
    if not first and not office.settings.allow_signup:
        raise NotAllowed("This server does not take new merchants")
    user = office.add_merchant(body.name, body.email, body.password.get_secret_value())
    return _session(office, user)


@router.post("/auth/login", tags=["people"])
def log_in(body: LogIn, request: Request) -> dict[str, Any]:
    office = _office(request)
    _slow_down(request, f"login:{body.email.lower()}", 10)
    user = office.login(body.email, body.password.get_secret_value())
    if user is None:
        raise NotLoggedIn("The email address or the password is wrong")
    return _session(office, user)


@router.post("/auth/demo", tags=["people"])
def demo(request: Request) -> dict[str, Any]:
    """Enter the demo shop. This address exists only if the server runs with DEMO=1."""
    office = _office(request)
    if not office.settings.demo:
        raise NotFound("This server has no demo")
    with office.db.read() as session:
        user = session.scalar(select(User).where(User.email == DEMO_EMAIL))
    if user is None:
        raise NotFound("The demo shop is not there yet. Start the server again with DEMO=1")
    return _session(office, user)


def _slow_down(request: Request, what: str, limit: int) -> None:
    wait = request.app.state.limiter.hit(f"{what}:{address(request)}", limit)
    if wait:
        raise TooMany(f"Too many tries. Wait {int(wait)} seconds")


@router.get("/me", tags=["people"])
def me(request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    office = _office(request)
    connection = office.connection(caller.merchant_id)
    return {
        "actor": caller.actor,
        "role": caller.role,
        "can": sorted(caller.can),
        "gateway": views.connection(connection),
        "demo": office.settings.demo,
        "ai": f"{office.settings.ai_provider}:{office.settings.ai_model}"
        if office.settings.ai_provider
        else None,
    }


class NewKey(Body):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(min_length=1, max_length=10)


@router.get("/keys", tags=["people"])
def keys(request: Request, caller: Caller = may("admin")) -> dict[str, Any]:
    with _office(request).db.read() as session:
        rows = session.scalars(
            select(ApiKey)
            .where(ApiKey.merchant_id == caller.merchant_id)
            .order_by(ApiKey.created_at.desc())
        ).all()
    return {"items": [views.key(k) for k in rows], "scopes": SCOPES}


@router.post("/keys", status_code=201, tags=["people"])
def add_key(body: NewKey, request: Request, caller: Caller = may("admin")) -> dict[str, Any]:
    text, key = _office(request).add_key(caller.merchant_id, body.name, body.scopes, caller.actor)
    return {**views.key(key), "key": text, "note": "This is the only time the key is shown"}


@router.delete("/keys/{key_id}", tags=["people"])
def revoke_key(key_id: str, request: Request, caller: Caller = may("admin")) -> dict[str, str]:
    _office(request).revoke_key(caller.merchant_id, key_id, caller.actor)
    return {"status": "revoked"}


class RazorpayKeys(Body):
    key_id: str = Field(max_length=80)
    key_secret: SecretStr
    webhook_secret: SecretStr


@router.put("/gateway/razorpay", tags=["people"])
def connect(body: RazorpayKeys, request: Request, caller: Caller = may("admin")) -> dict[str, Any]:
    """Connect Razorpay in test mode. Live keys are refused."""
    if caller.actor == f"person:{DEMO_EMAIL}":
        raise NotAllowed("The demo shop stays with the sandbox. Sign up to connect Razorpay")
    connection = _office(request).connect_razorpay(
        caller.merchant_id,
        body.key_id,
        body.key_secret.get_secret_value(),
        body.webhook_secret.get_secret_value(),
        caller.actor,
    )
    return views.connection(connection)


# Orders and payments


class NewOrder(Body):
    amount: int = Field(gt=0, le=10**13, strict=True, description="In paise, as a whole number")
    currency: str = Field(default="INR", pattern=r"^[A-Za-z]{3}$")
    reference: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=255)
    note: str = Field(default="", max_length=2000, description="Written by the customer")
    traces: dict[Literal["email", "phone", "device", "card", "ip"], str] = Field(
        default_factory=dict, description="Kept as fingerprints only, to find connected orders"
    )


@router.post("/orders", status_code=201, tags=["orders"])
def create_order(
    body: NewOrder, key: Key, request: Request, caller: Caller = may("orders")
) -> dict[str, Any]:
    office = _office(request)
    traces = {kind: value for kind, value in body.traces.items() if value}
    for kind, value in traces.items():
        risk.normal(kind, value)
    desk = office.desk(caller.merchant_id)
    order = desk.create_order(
        body.amount,
        body.currency,
        key=key,
        actor=caller.actor,
        reference=body.reference,
        description=body.description,
        note=body.note,
    )
    if traces:
        from invarpay.models import Trace

        with office.db.tx() as session:
            if not session.scalar(select(Trace.id).where(Trace.order_id == order.id).limit(1)):
                risk.trace(
                    session,
                    office.key_text("traces"),
                    order,
                    {str(k): v for k, v in traces.items()},
                )
    return views.order(order)


@router.get("/orders", tags=["orders"])
def orders(
    request: Request,
    status: Annotated[str, Query(max_length=20)] = "",
    page: Page = 1,
    size: Size = 25,
    caller: Caller = may("read"),
) -> dict[str, Any]:
    query = select(Order).where(Order.merchant_id == caller.merchant_id)
    if status == "unclear":
        unclear = select(Payment.order_id).where(
            Payment.merchant_id == caller.merchant_id,
            Payment.status.in_(("unknown", "initiated", "pending", "authorized")),
        )
        query = query.where(Order.id.in_(unclear))
    elif status:
        query = query.where(Order.status == status)
    with _office(request).db.read() as session:
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = session.scalars(
            query.options(selectinload(Order.payments))
            .order_by(Order.created_at.desc(), Order.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        return {"items": [views.order(o) for o in rows], "total": total, "page": page, "size": size}


@router.get("/orders/{order_id}", tags=["orders"])
def order(order_id: str, request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    """The order with everything that belongs to it: payments, refunds, events and entries."""
    with _office(request).db.read() as session:
        row = session.scalar(
            select(Order)
            .options(selectinload(Order.payments))
            .where(Order.id == order_id, Order.merchant_id == caller.merchant_id)
        )
        if row is None:
            raise NotFound("There is no such order")
        ids = [p.id for p in row.payments]
        settled = session.scalars(
            select(SettlementRow).where(SettlementRow.payment_id.in_(ids))
        ).all()
        found = session.scalars(
            select(Investigation)
            .where(Investigation.payment_id.in_(ids))
            .order_by(Investigation.created_at.desc())
            .limit(1)
        ).first()
        return {
            **views.order(row),
            "refunds": [
                views.refund(r)
                for r in session.scalars(select(Refund).where(Refund.payment_id.in_(ids)))
            ],
            "incidents": [
                views.incident(i)
                for i in session.scalars(select(Incident).where(Incident.order_id == order_id))
            ],
            "events": [
                views.event(e)
                for e in session.scalars(
                    select(AuditEvent)
                    .where(
                        AuditEvent.merchant_id == caller.merchant_id,
                        AuditEvent.order_id == order_id,
                    )
                    .order_by(AuditEvent.number)
                    .limit(300)
                )
            ],
            "entries": [
                views.entry(e)
                for e in session.scalars(
                    select(Entry)
                    .where(Entry.merchant_id == caller.merchant_id, Entry.order_id == order_id)
                    .order_by(Entry.at)
                )
            ],
            "settled": [views.settlement_row(r) for r in settled],
            "investigation": found.report if found else None,
        }


@router.post("/orders/{order_id}/pay", status_code=201, tags=["orders"])
def pay(
    order_id: str, key: Key, request: Request, caller: Caller = may("orders")
) -> dict[str, Any]:
    """
    Start a payment. If an earlier payment of the order is not decided, the gateway is asked
    first, and the answer is 409 as long as a second charge could be a double charge.
    """
    office = _office(request)
    payment = office.desk(caller.merchant_id).pay(order_id, key=key, actor=caller.actor)
    office.pump(caller.merchant_id)
    connection = office.connection(caller.merchant_id)
    desk = office.desk(caller.merchant_id)
    return {
        **views.payment(desk.payment(payment.id)),
        "checkout": {
            "provider": connection.provider,
            "key_id": connection.key_id,
            "order_id": desk.order(order_id).gateway_order_id,
        },
    }


@router.post("/orders/{order_id}/check", tags=["orders"])
def check(order_id: str, request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    """Ask the gateway what really happened, and write it down."""
    return _office(request).desk(caller.merchant_id).check(order_id, caller.actor)


class Ask(Body):
    propose: bool = Field(default=False, description="Turn the recommendation into a proposal")


@router.post("/payments/{payment_id}/investigate", tags=["orders"])
def ask(
    payment_id: str, body: Ask, request: Request, caller: Caller = may("read")
) -> dict[str, Any]:
    """Evidence, report, gate. Moves no money; at most it leaves a proposal for a person."""
    if body.propose and "propose" not in caller.can:
        raise NotAllowed("This needs the permission “propose”")
    office = _office(request)
    _slow_down(request, f"ai:{caller.merchant_id}", 30)
    return investigate(
        office.desk(caller.merchant_id),
        payment_id,
        brain_from(office.settings),
        propose=body.propose,
    )


# Proposals and incidents


class Proposal(Body):
    action: Literal["retry", "refund"]
    order_id: str | None = None
    payment_id: str | None = None
    amount: int = Field(default=0, ge=0, strict=True)
    reason: str = Field(default="", max_length=500)


@router.get("/proposals", tags=["decisions"])
def proposals(
    request: Request,
    status: Annotated[str, Query(max_length=10)] = "",
    page: Page = 1,
    size: Size = 50,
    caller: Caller = may("read"),
) -> dict[str, Any]:
    query = select(Approval).where(Approval.merchant_id == caller.merchant_id)
    if status:
        query = query.where(Approval.status == status)
    with _office(request).db.read() as session:
        rows = session.scalars(
            query.order_by(Approval.created_at.desc()).offset((page - 1) * size).limit(size)
        ).all()
    return {"items": [views.approval(a) for a in rows]}


@router.post("/proposals", status_code=201, tags=["decisions"])
def propose(body: Proposal, request: Request, caller: Caller = may("propose")) -> dict[str, Any]:
    approval = (
        _office(request)
        .desk(caller.merchant_id)
        .propose(
            body.action,
            caller.actor,
            order_id=body.order_id,
            payment_id=body.payment_id,
            amount=body.amount,
            reason=body.reason,
        )
    )
    return views.approval(approval)


@router.post("/proposals/{approval_id}/{answer}", tags=["decisions"])
def answer(
    approval_id: str,
    answer: Literal["approve", "reject"],
    request: Request,
    caller: Caller = may("approve"),
) -> dict[str, Any]:
    """Only for people. No API key has this permission."""
    if not caller.person:
        raise NotAllowed("Only a person can decide this")
    office = _office(request)
    approval = office.desk(caller.merchant_id).decide(
        approval_id, answer == "approve", caller.actor
    )
    office.pump(caller.merchant_id)
    return views.approval(approval)


@router.get("/incidents", tags=["decisions"])
def incidents(
    request: Request,
    status: Literal["open", "closed", ""] = "open",
    page: Page = 1,
    size: Size = 50,
    caller: Caller = may("read"),
) -> dict[str, Any]:
    query = select(Incident).where(Incident.merchant_id == caller.merchant_id)
    if status:
        query = query.where(Incident.status == status)
    with _office(request).db.read() as session:
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = session.scalars(
            query.order_by(Incident.opened_at.desc()).offset((page - 1) * size).limit(size)
        ).all()
    return {"items": [views.incident(i) for i in rows], "total": total}


class Closing(Body):
    note: str = Field(min_length=3, max_length=500)


@router.post("/incidents/{incident_id}/close", tags=["decisions"])
def close(
    incident_id: str, body: Closing, request: Request, caller: Caller = may("approve")
) -> dict[str, str]:
    _office(request).desk(caller.merchant_id).close_incident(incident_id, body.note, caller.actor)
    return {"status": "closed"}


# Webhooks


@router.post("/webhooks/{connection_id}", tags=["webhooks"])
async def webhook(
    connection_id: str,
    request: Request,
    x_razorpay_signature: Annotated[str, Header()] = "",
    x_razorpay_event_id: Annotated[str, Header()] = "",
) -> dict[str, str]:
    """
    For the gateway. The merchant is known from the address, and the signature proves the sender.
    """
    from starlette.concurrency import run_in_threadpool

    body = await request.body()
    office = _office(request)

    def work() -> dict[str, str]:
        with office.db.read() as session:
            connection = session.get(Connection, connection_id)
        if connection is None:
            raise NotFound("There is no such address")
        desk = office.desk(connection.merchant_id)
        return desk.webhook(
            body,
            x_razorpay_signature,
            x_razorpay_event_id,
            office.webhook_secret(connection),
        )

    return await run_in_threadpool(work)


# Books, settlements and the record


@router.get("/money", tags=["books"])
def where_is_the_money(
    request: Request,
    currency: Annotated[str, Query(pattern=r"^[A-Z]{3}$")] = "INR",
    caller: Caller = may("read"),
) -> dict[str, Any]:
    office = _office(request)
    result = Settlements(office.desk(caller.merchant_id)).money_map(currency)
    with office.db.read() as session:
        counts = session.execute(
            select(Order.status, func.count())
            .where(Order.merchant_id == caller.merchant_id)
            .group_by(Order.status)
        ).all()
        waiting = session.scalar(
            select(func.count(Approval.id)).where(
                Approval.merchant_id == caller.merchant_id, Approval.status == "waiting"
            )
        )
        open_ = session.scalar(
            select(func.count(Incident.id)).where(
                Incident.merchant_id == caller.merchant_id, Incident.status == "open"
            )
        )
    return {
        **result,
        "orders": {row[0]: row[1] for row in counts},
        "proposals_waiting": waiting,
        "incidents_open": open_,
    }


@router.get("/ledger", tags=["books"])
def books(
    request: Request,
    currency: Annotated[str, Query(pattern=r"^[A-Z]{3}$")] = "INR",
    caller: Caller = may("read"),
) -> dict[str, Any]:
    with _office(request).db.read() as session:
        return ledger.statement(session, caller.merchant_id, currency)


@router.get("/ledger/entries", tags=["books"])
def entries(
    request: Request, page: Page = 1, size: Size = 25, caller: Caller = may("read")
) -> dict[str, Any]:
    query = select(Entry).where(Entry.merchant_id == caller.merchant_id)
    with _office(request).db.read() as session:
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = session.scalars(
            query.options(selectinload(Entry.lines))
            .order_by(Entry.at.desc(), Entry.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        return {"items": [views.entry(e) for e in rows], "total": total}


class Report(Body):
    report: str = Field(min_length=2, max_length=9_000_000, description="CSV or JSON, as text")


class FromGateway(Body):
    year: int = Field(ge=2015, le=2100)
    month: int = Field(ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31)


class BankCredit(Body):
    utr: str = Field(min_length=4, max_length=80)
    amount: int = Field(gt=0, strict=True)


@router.get("/settlements", tags=["books"])
def settlements(
    request: Request, page: Page = 1, size: Size = 20, caller: Caller = may("read")
) -> dict[str, Any]:
    with _office(request).db.read() as session:
        rows = session.scalars(
            select(Settlement)
            .options(selectinload(Settlement.rows))
            .where(Settlement.merchant_id == caller.merchant_id)
            .order_by(Settlement.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        return {"items": [views.settlement(s) for s in rows]}


@router.post("/settlements/import", tags=["books"])
def import_report(
    body: Report, request: Request, caller: Caller = may("settlements")
) -> dict[str, Any]:
    desk = _office(request).desk(caller.merchant_id)
    return Settlements(desk).load(read_report(body.report), caller.actor)


@router.post("/settlements/fetch", tags=["books"])
def fetch_report(
    body: FromGateway, request: Request, caller: Caller = may("settlements")
) -> dict[str, Any]:
    desk = _office(request).desk(caller.merchant_id)
    return Settlements(desk).fetch(body.year, body.month, body.day, caller.actor)


@router.post("/settlements/bank", tags=["books"])
def bank(body: BankCredit, request: Request, caller: Caller = may("settlements")) -> dict[str, Any]:
    desk = _office(request).desk(caller.merchant_id)
    return Settlements(desk).bank_credit(body.utr, body.amount, caller.actor)


class Head(Body):
    count: int = Field(ge=1)
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    root: str = Field(default="", pattern=r"^([0-9a-f]{64})?$")


@router.get("/audit", tags=["record"])
def record(
    request: Request, page: Page = 1, size: Size = 50, caller: Caller = may("read")
) -> dict[str, Any]:
    query = select(AuditEvent).where(AuditEvent.merchant_id == caller.merchant_id)
    with _office(request).db.read() as session:
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = session.scalars(
            query.order_by(AuditEvent.number.desc()).offset((page - 1) * size).limit(size)
        ).all()
        return {"items": [views.event(e) for e in rows], "total": total}


@router.post("/audit/verify", tags=["record"])
def verify(
    request: Request, noted: Head | None = None, caller: Caller = may("read")
) -> dict[str, Any]:
    """Compute every hash again. Send the head that you noted earlier to compare with it."""
    with _office(request).db.read() as session:
        return audit.verify(session, caller.merchant_id, noted.model_dump() if noted else None)


@router.get("/audit/{event_id}/proof", tags=["record"])
def proof(event_id: str, request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    """Proves one event to somebody else, without showing the others."""
    with _office(request).db.read() as session:
        result = audit.prove(session, caller.merchant_id, event_id)
    if result is None:
        raise NotFound("There is no such event")
    return result


# Connected orders, and the code scanner


@router.get("/risk", tags=["tools"])
def connected(request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    with _office(request).db.read() as session:
        return risk.Graph(session, caller.merchant_id).picture()


@router.get("/risk/{order_id}", tags=["tools"])
def score(order_id: str, request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    with _office(request).db.read() as session:
        graph = risk.Graph(session, caller.merchant_id)
        if order_id not in graph.orders:
            raise NotFound("There is no such order")
        return graph.score(order_id)


class Code(Body):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    code: str = Field(min_length=1, max_length=200_000)
    filename: str = Field(default="code.py", max_length=100)


@router.post("/scan", tags=["tools"])
def scan(body: Code, caller: Caller = may("read")) -> dict[str, Any]:
    """Scans the text that is sent. The server never opens a file for this."""
    try:
        findings = scan_text(body.code, body.filename)
    except (SyntaxError, ValueError, RecursionError) as error:
        raise InvarPayError(f"The code cannot be read: {error}") from error
    return {"findings": [f.as_dict() for f in findings]}


@router.get("/scan/rules", tags=["tools"])
def rules() -> dict[str, Any]:
    return {"items": [rule._asdict() for rule in RULES.values()]}


# The shop for agents


class NewCart(Body):
    buyer: str = Field(min_length=3, max_length=120, description="Phone or email of the buyer")
    items: list[dict[str, Any]] = Field(min_length=1, max_length=50)
    cart_id: str = ""


class BuyerCode(Body):
    code: str = Field(pattern=r"^\d{6}$")


def _shop(request: Request, caller: Caller) -> Shop:
    office = _office(request)
    return Shop(office.desk(caller.merchant_id), office.key_text("carts"))


@router.get("/products", tags=["shop"])
def products(request: Request, caller: Caller = may("read")) -> dict[str, Any]:
    return {"items": [views.product(p) for p in _shop(request, caller).products()]}


@router.post("/carts", status_code=201, tags=["shop"])
def fill_cart(body: NewCart, request: Request, caller: Caller = may("shop")) -> dict[str, Any]:
    return views.cart(
        _shop(request, caller).fill(body.buyer, body.items, caller.actor, body.cart_id)
    )


@router.post("/carts/{cart_id}/ask", tags=["shop"])
def ask_buyer(cart_id: str, request: Request, caller: Caller = may("shop")) -> dict[str, Any]:
    """Send the buyer a code. It is not part of the answer."""
    if _office(request).connection(caller.merchant_id).provider != "sandbox":
        raise Conflict("InvarPay can only send codes to the phone of the sandbox so far")
    cart = _shop(request, caller).ask(cart_id, caller.actor)
    return {**views.cart(cart), "note": "The buyer got a code. Ask the buyer for it"}


@router.post("/carts/{cart_id}/buy", status_code=201, tags=["shop"])
def buy(
    cart_id: str, body: BuyerCode, request: Request, caller: Caller = may("shop")
) -> dict[str, Any]:
    return views.order(_shop(request, caller).buy(cart_id, body.code, caller.actor))


@router.get("/messages", tags=["shop"])
def phone(request: Request, caller: Caller = may("phone")) -> dict[str, Any]:
    """The phone of the buyer, in the sandbox. API keys cannot get this permission."""
    if _office(request).connection(caller.merchant_id).provider != "sandbox":
        raise NotFound("Only the sandbox has a phone")
    with _office(request).db.read() as session:
        rows = session.scalars(
            select(Message)
            .where(Message.merchant_id == caller.merchant_id)
            .order_by(Message.sent_at.desc())
            .limit(10)
        ).all()
    return {
        "items": [
            {
                "id": m.id,
                "cart_id": m.cart_id,
                "to": m.recipient,
                "text": m.text,
                "at": m.sent_at.isoformat(),
            }
            for m in rows
        ]
    }


# The sandbox gateway: things that customers, banks and bad luck do


class Trouble(Body):
    what: Literal[
        "answer lost", "request lost", "refund answer lost", "decline",
        "webhooks lost", "webhooks work", "gateway down", "gateway works",
    ]  # fmt: skip


class CustomerPays(Body):
    order_id: str
    outcome: Literal["success", "decline", "pending"] = "success"
    amount: int | None = Field(default=None, gt=0, strict=True)


class BankSays(Body):
    payment_id: str
    answer: Literal["yes", "timeout"]


class PayOut(Body):
    fee_bps: int = Field(default=200, ge=0, le=1000)


@router.post("/sandbox/trouble", tags=["sandbox"])
def trouble(body: Trouble, request: Request, caller: Caller = may("sandbox")) -> dict[str, Any]:
    state = _sandbox(request, caller).trouble
    if body.what == "answer lost":
        state.answer_lost.append("charge")
    elif body.what == "request lost":
        state.request_lost.append("charge")
    elif body.what == "refund answer lost":
        state.answer_lost.append("refund")
    elif body.what == "decline":
        state.decline += 1
    elif body.what.startswith("webhooks"):
        state.webhooks_lost = body.what == "webhooks lost"
    else:
        state.down = body.what == "gateway down"
    return {
        "next": [*state.answer_lost, *state.request_lost],
        "webhooks_lost": state.webhooks_lost,
        "down": state.down,
    }


def _sandbox(request: Request, caller: Caller) -> Any:
    office = _office(request)
    if office.connection(caller.merchant_id).provider != "sandbox":
        raise NotFound("This merchant uses Razorpay, not the sandbox")
    return office.sandbox(caller.merchant_id)


@router.post("/sandbox/customer", tags=["sandbox"])
def customer(
    body: CustomerPays, request: Request, caller: Caller = may("sandbox")
) -> dict[str, Any]:
    """A customer pays on the gateway's page."""
    office = _office(request)
    sandbox = _sandbox(request, caller)
    order = office.desk(caller.merchant_id).order(body.order_id)
    if not order.gateway_order_id:
        raise Conflict("The gateway does not know this order yet")
    try:
        sandbox.pay(order.gateway_order_id, body.outcome, body.amount)
    except GatewayError as error:
        raise Conflict(str(error)) from error
    return {"webhooks": office.pump(caller.merchant_id)}


@router.post("/sandbox/bank", tags=["sandbox"])
def bank_says(body: BankSays, request: Request, caller: Caller = may("sandbox")) -> dict[str, Any]:
    office = _office(request)
    sandbox = _sandbox(request, caller)
    name = office.desk(caller.merchant_id).payment(body.payment_id).gateway_payment_id
    if not name:
        raise Conflict("The gateway does not know this payment")
    (sandbox.bank_says_yes if body.answer == "yes" else sandbox.time_out)(name)
    return {"webhooks": office.pump(caller.merchant_id)}


@router.post("/sandbox/settle", tags=["sandbox"])
def pay_out(body: PayOut, request: Request, caller: Caller = may("sandbox")) -> dict[str, Any]:
    batch = _sandbox(request, caller).settle(fee_bps=body.fee_bps)
    if batch is None:
        raise Conflict("The gateway holds nothing that it could pay out")
    return dict(batch)


@router.post("/sandbox/worker", tags=["sandbox"])
def worker(request: Request, caller: Caller = may("sandbox")) -> dict[str, int]:
    """One round of the worker for this merchant, now."""
    return _office(request).desk(caller.merchant_id).sweep()
