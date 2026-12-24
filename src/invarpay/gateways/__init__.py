"""Payment gateways: a sandbox that can be broken on purpose, and Razorpay in test mode."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class GatewayPayment:
    """What the gateway says about a payment."""

    id: str
    order_id: str | None
    status: str
    amount: int
    currency: str
    refunded: int = 0
    method: str = ""
    error: str = ""


@dataclass(frozen=True)
class GatewayRefund:
    id: str
    payment_id: str
    amount: int
    currency: str
    status: str  # pending, processed or failed
    receipt: str = ""  # our own id of the refund


class Gateway(Protocol):
    """
    Raises Refused when the gateway said no, and AnswerLost when it is not known what happened.
    The difference is the whole point.
    """

    name: str
    # Can we charge by ourselves (saved card, mandate), or does the customer pay on a page?
    can_charge: bool

    def create_order(self, amount: int, currency: str, receipt: str) -> str: ...

    def charge(self, order_id: str) -> GatewayPayment: ...

    def payments_of(self, order_id: str) -> list[GatewayPayment]: ...

    def refund(self, payment_id: str, amount: int, key: str) -> GatewayRefund: ...

    def refunds_of(self, payment_id: str) -> list[GatewayRefund]: ...

    def settlement_rows(self, year: int, month: int, day: int | None) -> list[dict[str, Any]]: ...


def read_payment(entity: dict[str, Any]) -> GatewayPayment:
    """From the payment entity that Razorpay sends in answers and webhooks."""
    return GatewayPayment(
        id=str(entity["id"]),
        order_id=entity.get("order_id") or None,
        status=str(entity["status"]),
        amount=int(entity["amount"]),
        currency=str(entity.get("currency") or "INR").upper(),
        refunded=int(entity.get("amount_refunded") or 0),
        method=str(entity.get("method") or ""),
        error=str(entity.get("error_description") or entity.get("error_code") or ""),
    )


def read_refund(entity: dict[str, Any]) -> GatewayRefund:
    return GatewayRefund(
        id=str(entity["id"]),
        payment_id=str(entity["payment_id"]),
        amount=int(entity["amount"]),
        currency=str(entity.get("currency") or "INR").upper(),
        status=str(entity.get("status") or "processed"),
        receipt=str(entity.get("receipt") or ""),
    )
