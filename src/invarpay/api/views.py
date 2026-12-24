"""How things look in an answer."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from invarpay import audit
from invarpay.models import (
    ApiKey,
    Approval,
    AuditEvent,
    Cart,
    Connection,
    Entry,
    Incident,
    Order,
    Payment,
    Product,
    Refund,
    Settlement,
    SettlementRow,
)
from invarpay.shop import total


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def payment(p: Payment) -> dict[str, Any]:
    return {
        "id": p.id,
        "order_id": p.order_id,
        "status": p.status,
        "amount": p.amount,
        "currency": p.currency,
        "refunded": p.refunded,
        "gateway_payment_id": p.gateway_payment_id,
        "method": p.method,
        "error": p.error,
        "booked_to": p.booked_to,
        "created_at": _time(p.created_at),
        "captured_at": _time(p.captured_at),
        "next_check_at": _time(p.next_check_at),
    }


def order(o: Order, *, payments: bool = True) -> dict[str, Any]:
    result = {
        "id": o.id,
        "reference": o.reference,
        "description": o.description,
        "note": o.note,
        "amount": o.amount,
        "currency": o.currency,
        "status": o.status,
        "gateway_order_id": o.gateway_order_id,
        "created_at": _time(o.created_at),
        "paid_at": _time(o.paid_at),
    }
    if payments:
        result["payments"] = [payment(p) for p in o.payments]
    return result


def refund(r: Refund) -> dict[str, Any]:
    return {"id": r.id, "payment_id": r.payment_id, "amount": r.amount, "currency": r.currency,
            "status": r.status, "created_at": _time(r.created_at)}  # fmt: skip


def incident(i: Incident) -> dict[str, Any]:
    return {
        "id": i.id,
        "kind": i.kind,
        "text": i.text,
        "status": i.status,
        "order_id": i.order_id,
        "payment_id": i.payment_id,
        "amount": i.amount,
        "currency": i.currency,
        "opened_at": _time(i.opened_at),
        "closed_at": _time(i.closed_at),
        "closing_note": i.closing_note,
    }


def approval(a: Approval) -> dict[str, Any]:
    return {
        "id": a.id,
        "action": a.action,
        "order_id": a.order_id,
        "payment_id": a.payment_id,
        "amount": a.amount,
        "currency": a.currency,
        "reason": a.reason,
        "proposed_by": a.proposed_by,
        "status": a.status,
        "decided_by": a.decided_by,
        "result": a.result,
        "created_at": _time(a.created_at),
        "expires_at": _time(a.expires_at),
    }


def entry(e: Entry) -> dict[str, Any]:
    return {
        "id": e.id,
        "source": e.source,
        "text": e.text,
        "currency": e.currency,
        "order_id": e.order_id,
        "at": _time(e.at),
        "lines": [{"account": x.account, "debit": x.debit, "credit": x.credit} for x in e.lines],
    }


def event(e: AuditEvent) -> dict[str, Any]:
    return {**audit.fields_of(e), "hash": e.hash}


def settlement(s: Settlement) -> dict[str, Any]:
    return {
        "id": s.id,
        "gateway_settlement_id": s.gateway_settlement_id,
        "utr": s.utr,
        "currency": s.currency,
        "net": s.net,
        "fee": s.fee,
        "tax": s.tax,
        "bank_amount": s.bank_amount,
        "bank_at": _time(s.bank_at),
        "created_at": _time(s.created_at),
        "rows": [settlement_row(r) for r in s.rows],
    }


def settlement_row(r: SettlementRow) -> dict[str, Any]:
    return {
        "entity_id": r.entity_id,
        "kind": r.kind,
        "amount": r.amount,
        "debit": r.debit,
        "credit": r.credit,
        "fee": r.fee,
        "tax": r.tax,
        "payment_id": r.payment_id,
        "verdict": r.verdict,
        "why": r.why,
    }


def key(k: ApiKey) -> dict[str, Any]:
    return {
        "id": k.id,
        "name": k.name,
        "scopes": k.scopes,
        "created_at": _time(k.created_at),
        "last_used_at": _time(k.last_used_at),
        "revoked_at": _time(k.revoked_at),
    }


def connection(c: Connection) -> dict[str, Any]:
    return {
        "id": c.id,
        "provider": c.provider,
        "key_id": c.key_id,
        "webhook_path": f"/v1/webhooks/{c.id}",
    }


def product(p: Product) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "description": p.description, "price": p.price,
            "currency": p.currency, "stock": p.stock}  # fmt: skip


def cart(c: Cart) -> dict[str, Any]:
    """The code is not in here, on purpose."""
    return {"id": c.id, "buyer": c.buyer, "items": c.items, "total": total(c),
            "currency": c.currency, "status": c.status, "order_id": c.order_id}  # fmt: skip
