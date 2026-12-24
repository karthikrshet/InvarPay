"""
The record of what happened, made so that a change shows.

Every event holds the SHA-256 of all its fields and of the event before it. `verify` computes all
of them again and names the first row that is wrong. The events are also the leaves of a Merkle
tree, so a single event can be proven to somebody who does not get to see the others.

What this cannot do: whoever may write to the database can compute a whole new chain. That is why
`head` exists. Note it somewhere else, and `verify` finds out if history before it was rewritten,
or if its last events were removed.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from invarpay.clock import new_id, now
from invarpay.models import AuditEvent, Merchant

START = "0" * 64


def _hash(fields: dict[str, Any]) -> str:
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def fields_of(event: AuditEvent) -> dict[str, Any]:
    """Everything that the hash covers. The same dictionary is what a proof hands out."""
    return {
        "id": event.id,
        "merchant": event.merchant_id,
        "number": event.number,
        "at": event.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "actor": event.actor,
        "action": event.action,
        "order": event.order_id,
        "payment": event.payment_id,
        "details": event.details,
        "previous": event.previous,
    }


def lock(session: Session, merchant_id: str) -> None:
    """
    Wait until nobody else changes the books of this merchant. SQLite does this by itself. The
    weaker kind of lock lets others add rows that only refer to the merchant.
    """
    session.scalar(
        select(Merchant.id).where(Merchant.id == merchant_id).with_for_update(key_share=True)
    )


def record(
    session: Session,
    merchant_id: str,
    actor: str,
    action: str,
    *,
    order_id: str | None = None,
    payment_id: str | None = None,
    **details: Any,
) -> AuditEvent:
    """Add an event. The lock on the merchant keeps two of them from getting the same number."""
    lock(session, merchant_id)
    last = session.execute(
        select(AuditEvent.number, AuditEvent.hash)
        .where(AuditEvent.merchant_id == merchant_id)
        .order_by(AuditEvent.number.desc())
        .limit(1)
    ).first()
    event = AuditEvent(
        id=new_id("ev"),
        merchant_id=merchant_id,
        number=last.number + 1 if last else 1,
        at=now(),
        actor=actor,
        action=action,
        order_id=order_id,
        payment_id=payment_id,
        details=json.loads(json.dumps(details)),
        previous=last.hash if last else START,
    )
    event.hash = _hash(fields_of(event))
    session.add(event)
    session.flush()
    return event


def _events(session: Session, merchant_id: str) -> list[AuditEvent]:
    return list(
        session.scalars(
            select(AuditEvent)
            .where(AuditEvent.merchant_id == merchant_id)
            .order_by(AuditEvent.number)
        )
    )


def verify(
    session: Session, merchant_id: str, noted: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute every hash again. `noted` is a head that was kept outside of the database."""
    events = _events(session, merchant_id)
    problem = ""
    where = 0
    previous = START
    for expected, event in enumerate(events, start=1):
        if event.number != expected:
            problem = f"Event {expected} is missing"
        elif event.previous != previous:
            problem = f"Event {expected} does not follow from the event before it"
        elif _hash(fields_of(event)) != event.hash:
            problem = f"Event {expected} was changed after it was written"
        if problem:
            where = expected
            break
        previous = event.hash
    if not problem and noted:
        count = int(noted.get("count", 0))
        if count > len(events):
            problem = f"The last {count - len(events)} events were removed"
            where = len(events) + 1
        elif count and events[count - 1].hash != noted.get("hash"):
            problem = f"History up to event {count} was rewritten"
            where = count
    return {
        "valid": not problem,
        "count": len(events),
        "problem": problem,
        "event_number": where or None,
        "event_id": events[where - 1].id if 0 < where <= len(events) else None,
        "compared_with_noted_head": bool(noted),
        "head": None if problem else _head(events),
    }


# The Merkle tree of RFC 6962: leaves and branches get different prefixes, so that a branch can
# never be passed off as a leaf.
def _leaf(event_hash: str) -> bytes:
    return hashlib.sha256(b"\x00" + bytes.fromhex(event_hash)).digest()


def _branch(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _levels(hashes: list[str]) -> list[list[bytes]]:
    levels = [[_leaf(value) for value in hashes]]
    while len(levels[-1]) > 1:
        below = levels[-1]
        above = [_branch(below[i], below[i + 1]) for i in range(0, len(below) - 1, 2)]
        if len(below) % 2:
            above.append(below[-1])
        levels.append(above)
    return levels


def _head(events: list[AuditEvent]) -> dict[str, Any]:
    if not events:
        return {"count": 0, "hash": START, "root": START}
    return {
        "count": len(events),
        "hash": events[-1].hash,
        "root": _levels([event.hash for event in events])[-1][0].hex(),
    }


def head(session: Session, merchant_id: str) -> dict[str, Any]:
    return _head(_events(session, merchant_id))


def prove(session: Session, merchant_id: str, event_id: str) -> dict[str, Any] | None:
    """One event, and the hashes with which anybody can compute the root of the tree from it."""
    events = _events(session, merchant_id)
    index = next((i for i, event in enumerate(events) if event.id == event_id), None)
    if index is None:
        return None
    levels = _levels([event.hash for event in events])
    path = []
    place = index
    for level in levels[:-1]:
        other = place ^ 1
        if other < len(level):
            path.append({"side": "left" if other < place else "right", "hash": level[other].hex()})
        place //= 2
    return {
        "event": fields_of(events[index]),
        "hash": events[index].hash,
        "path": path,
        "head": _head(events),
    }


def check_proof(proof: dict[str, Any], root: str | None = None) -> bool:
    """Needs no database and no trust: only the proof, and a root that was noted before."""
    try:
        if _hash(proof["event"]) != proof["hash"]:
            return False
        value = _leaf(proof["hash"])
        for step in proof["path"]:
            other = bytes.fromhex(step["hash"])
            value = _branch(other, value) if step["side"] == "left" else _branch(value, other)
        return value.hex() == (root or proof["head"]["root"])
    except (KeyError, TypeError, ValueError):
        return False
