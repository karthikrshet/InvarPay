"""The tables. Amounts are whole numbers of the smallest unit; every row belongs to one merchant."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from invarpay.clock import now
from invarpay.db import UtcTime
from invarpay.states import Status

Id = String(40)
# The newest file in migrations/versions. A server refuses to work with a database of another age.
SCHEMA = "0001"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {  # noqa: RUF012
        datetime: UtcTime(),
        dict[str, Any]: JSON(),
        list[Any]: JSON(),
        int: BigInteger().with_variant(Integer(), "sqlite"),
    }


class Merchant(Base):
    __tablename__ = "merchants"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # What the gateway agreed to charge, in hundredths of a percent, and when it has to pay out
    fee_bps: Mapped[int] = mapped_column(default=200)
    tax_bps: Mapped[int] = mapped_column(default=1800)
    settlement_days: Mapped[int] = mapped_column(default=2)
    created_at: Mapped[datetime] = mapped_column(default=now)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10))  # owner, member or viewer
    created_at: Mapped[datetime] = mapped_column(default=now)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    secret_hash: Mapped[str] = mapped_column(String(64))
    scopes: Mapped[list[Any]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=now)
    last_used_at: Mapped[datetime | None] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column()


class Connection(Base):
    """The gateway of a merchant: the sandbox, or Razorpay in test mode."""

    __tablename__ = "connections"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), unique=True)
    provider: Mapped[str] = mapped_column(String(20))
    key_id: Mapped[str] = mapped_column(String(80), default="")
    key_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Order(Base):
    """What a customer owes. It has one order at the gateway, however often the customer tries."""

    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    reference: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(String(255), default="")
    note: Mapped[str] = mapped_column(Text, default="")  # written by the customer: never trusted
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20), default="open")
    gateway_order_id: Mapped[str | None] = mapped_column(String(80))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(default=now)
    paid_at: Mapped[datetime | None] = mapped_column()
    payments: Mapped[list[Payment]] = relationship(
        back_populates="order", order_by="Payment.created_at"
    )
    __table_args__ = (
        UniqueConstraint("merchant_id", "idempotency_key"),
        UniqueConstraint("merchant_id", "gateway_order_id"),
        CheckConstraint("amount > 0", name="amount"),
        Index(None, "merchant_id", "created_at"),
    )


class Payment(Base):
    """One try to pay an order. It is written down before the gateway is asked."""

    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=Status.INITIATED.value)
    amount: Mapped[int] = mapped_column()  # what the gateway says; until then, what we asked for
    currency: Mapped[str] = mapped_column(String(3))
    refunded: Mapped[int] = mapped_column(default=0)
    gateway_payment_id: Mapped[str | None] = mapped_column(String(80))
    method: Mapped[str] = mapped_column(String(30), default="")
    error: Mapped[str] = mapped_column(String(255), default="")
    # The account that got the money of this payment. A refund has to come out of the same one.
    booked_to: Mapped[str] = mapped_column(String(4), default="")
    idempotency_key: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(default=now)
    captured_at: Mapped[datetime | None] = mapped_column()
    next_check_at: Mapped[datetime | None] = mapped_column()
    order: Mapped[Order | None] = relationship(back_populates="payments")
    __table_args__ = (
        UniqueConstraint("merchant_id", "idempotency_key"),
        UniqueConstraint("merchant_id", "gateway_payment_id"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint("refunded >= 0", name="refunded"),
        Index(None, "merchant_id", "created_at"),
        Index(None, "next_check_at"),
    )

    @property
    def state(self) -> Status:
        return Status(self.status)


class Refund(Base):
    __tablename__ = "refunds"
    id: Mapped[str] = mapped_column(Id, primary_key=True)  # also the idempotency key
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), index=True)
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20))  # requested, unknown, processed or failed
    gateway_refund_id: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(default=now)
    __table_args__ = (
        UniqueConstraint("merchant_id", "gateway_refund_id"),
        CheckConstraint("amount > 0", name="amount"),
    )


class Delivery(Base):
    """A webhook that arrived. The unique event id makes the second delivery harmless."""

    __tablename__ = "deliveries"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    event_id: Mapped[str] = mapped_column(String(120))
    event: Mapped[str] = mapped_column(String(60))
    subject: Mapped[str] = mapped_column(String(80), default="")
    body: Mapped[dict[str, Any]] = mapped_column()
    times: Mapped[int] = mapped_column(default=1)
    received_at: Mapped[datetime] = mapped_column(default=now)
    __table_args__ = (UniqueConstraint("merchant_id", "event_id"),)


class Incident(Base):
    """Something about money that a person has to know."""

    __tablename__ = "incidents"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    kind: Mapped[str] = mapped_column(String(40))
    about: Mapped[str] = mapped_column(String(80))  # what it is about; one incident per kind
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), index=True)
    payment_id: Mapped[str | None] = mapped_column(ForeignKey("payments.id"), index=True)
    amount: Mapped[int] = mapped_column(default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open")
    opened_at: Mapped[datetime] = mapped_column(default=now)
    closed_at: Mapped[datetime | None] = mapped_column()
    closing_note: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (
        UniqueConstraint("merchant_id", "kind", "about"),
        Index(None, "merchant_id", "status"),
    )


class Entry(Base):
    """One journal entry. `source` names what caused it, so nothing is ever booked twice."""

    __tablename__ = "entries"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    source: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(String(3))
    order_id: Mapped[str | None] = mapped_column(String(40), index=True)
    at: Mapped[datetime] = mapped_column(default=now)
    lines: Mapped[list[Line]] = relationship(order_by="Line.id")
    __table_args__ = (
        UniqueConstraint("merchant_id", "source"),
        Index(None, "merchant_id", "at"),
    )


class Line(Base):
    __tablename__ = "lines"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entry_id: Mapped[str] = mapped_column(ForeignKey("entries.id"), index=True)
    account: Mapped[str] = mapped_column(String(4), index=True)
    debit: Mapped[int] = mapped_column(default=0)
    credit: Mapped[int] = mapped_column(default=0)
    __table_args__ = (
        CheckConstraint("debit >= 0 AND credit >= 0 AND (debit = 0) <> (credit = 0)", name="side"),
    )


class Settlement(Base):
    """A batch in which the gateway pays out what it holds."""

    __tablename__ = "settlements"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    gateway_settlement_id: Mapped[str] = mapped_column(String(80))
    utr: Mapped[str] = mapped_column(String(80), default="")
    currency: Mapped[str] = mapped_column(String(3))
    net: Mapped[int] = mapped_column(default=0)
    fee: Mapped[int] = mapped_column(default=0)
    tax: Mapped[int] = mapped_column(default=0)
    bank_amount: Mapped[int | None] = mapped_column()
    bank_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=now)
    rows: Mapped[list[SettlementRow]] = relationship(order_by="SettlementRow.id")
    __table_args__ = (UniqueConstraint("merchant_id", "gateway_settlement_id"),)


class SettlementRow(Base):
    __tablename__ = "settlement_rows"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    settlement_id: Mapped[str] = mapped_column(ForeignKey("settlements.id"), index=True)
    entity_id: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column()
    debit: Mapped[int] = mapped_column()
    credit: Mapped[int] = mapped_column()
    fee: Mapped[int] = mapped_column()  # without the tax
    tax: Mapped[int] = mapped_column()
    payment_id: Mapped[str | None] = mapped_column(ForeignKey("payments.id"), index=True)
    verdict: Mapped[str] = mapped_column(String(30))
    why: Mapped[str] = mapped_column(String(255), default="")
    __table_args__ = (UniqueConstraint("settlement_id", "entity_id"),)


class AuditEvent(Base):
    """What happened, in order. Each row holds the hash of the row before it."""

    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    number: Mapped[int] = mapped_column()
    at: Mapped[datetime] = mapped_column()
    actor: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(60))
    order_id: Mapped[str | None] = mapped_column(String(40), index=True)
    payment_id: Mapped[str | None] = mapped_column(String(40), index=True)
    details: Mapped[dict[str, Any]] = mapped_column()
    previous: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("merchant_id", "number"),)


class Approval(Base):
    """An action with money that somebody proposed. Only a person can say yes."""

    __tablename__ = "approvals"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    action: Mapped[str] = mapped_column(String(20))
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"))
    payment_id: Mapped[str | None] = mapped_column(ForeignKey("payments.id"))
    amount: Mapped[int] = mapped_column(default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    reason: Mapped[str] = mapped_column(Text, default="")
    proposed_by: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(10), default="waiting")
    decided_by: Mapped[str] = mapped_column(String(120), default="")
    result: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)
    expires_at: Mapped[datetime] = mapped_column()
    __table_args__ = (Index(None, "merchant_id", "status"),)


class Investigation(Base):
    __tablename__ = "investigations"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), index=True)
    report: Mapped[dict[str, Any]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=now)


class Trace(Base):
    """A fingerprint of an email, phone, device or card. The value itself is not stored."""

    __tablename__ = "traces"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"))
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    fingerprint: Mapped[str] = mapped_column(String(64))
    hint: Mapped[str] = mapped_column(String(80))
    __table_args__ = (Index(None, "merchant_id", "kind", "fingerprint"),)


class Product(Base):
    __tablename__ = "products"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(255), default="")
    price: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    stock: Mapped[int] = mapped_column()
    __table_args__ = (
        CheckConstraint("price > 0", name="price"),
        CheckConstraint("stock >= 0", name="stock"),
    )


class Cart(Base):
    """What an agent wants to buy for somebody. The buyer confirms exactly this, or nothing."""

    __tablename__ = "carts"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    buyer: Mapped[str] = mapped_column(String(120))
    items: Mapped[list[Any]] = mapped_column()
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(12), default="open")  # asked, confirmed, ordered
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    code_tries: Mapped[int] = mapped_column(default=0)
    code_expires_at: Mapped[datetime | None] = mapped_column()
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"))
    created_at: Mapped[datetime] = mapped_column(default=now)


class Message(Base):
    """The buyer's phone. Agents have no permission to read it."""

    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(Id, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey("merchants.id"), index=True)
    cart_id: Mapped[str] = mapped_column(ForeignKey("carts.id"))
    recipient: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(default=now)
