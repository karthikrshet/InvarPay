"""
Who is connected with whom?

One order looks harmless. Nine orders with nine emails, one phone and one device do not. Emails,
phones, devices, cards and addresses are turned into fingerprints, and orders that share one are
connected. A score only adds up reasons that can be read. It blocks nobody: a person looks at it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections import defaultdict
from datetime import timedelta
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from invarpay import money
from invarpay.errors import InvarPayError
from invarpay.models import Order, Trace

KINDS = ("email", "phone", "device", "card", "ip")
# Something that this many orders share says nothing: the address of a mobile network, for example
COMMON = 40
THROWAWAY = frozenset(
    {
        "10minutemail.com", "dispostable.com", "getnada.com", "guerrillamail.com", "maildrop.cc",
        "mailinator.com", "sharklasers.com", "temp-mail.org", "tempmail.com", "throwawaymail.com",
        "trashmail.com", "yopmail.com",
    }
)  # fmt: skip


def normal(kind: str, value: str) -> str:
    """Different spellings of the same thing become one."""
    value = value.strip().lower()
    if kind == "email":
        name, _, domain = value.partition("@")
        if not name or "." not in domain:
            raise InvarPayError("This is not an email address")
        name = name.split("+", 1)[0]
        if domain in ("gmail.com", "googlemail.com"):
            name, domain = name.replace(".", ""), "gmail.com"
        return f"{name}@{domain}"
    if kind == "phone":
        digits = re.sub(r"\D", "", value)
        if len(digits) < 7:
            raise InvarPayError("This is not a phone number")
        return digits[-10:]
    if kind == "card" and re.fullmatch(r"[\d ]{12,23}", value):
        raise InvarPayError("Never send a card number. Send the token or the fingerprint of it")
    return value


def hint(kind: str, value: str) -> str:
    """Enough for a person to recognise it, too little to use it."""
    if kind == "email":
        name, _, domain = value.partition("@")
        return f"{name[:2]}***@{domain}"
    return f"***{value[-4:]}" if len(value) > 5 else "***"


def trace(session: Session, secret: str, order: Order, details: dict[str, str]) -> None:
    for kind, raw in details.items():
        if kind not in KINDS or not raw:
            continue
        value = normal(kind, raw)
        # With a key of our own, so that nobody can look an address up in a table of hashes
        print_ = hmac.new(secret.encode(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()
        throwaway = kind == "email" and value.partition("@")[2] in THROWAWAY
        session.add(
            Trace(
                merchant_id=order.merchant_id,
                order_id=order.id,
                kind=kind,
                fingerprint=print_,
                hint=hint(kind, value) + (" (throwaway)" if throwaway else ""),
            )
        )


class Graph:
    """Orders and what they share, for one merchant."""

    def __init__(self, session: Session, merchant_id: str, limit: int = 5000) -> None:
        orders = session.scalars(
            select(Order)
            .options(selectinload(Order.payments))
            .where(Order.merchant_id == merchant_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
        ).all()
        self.orders = {order.id: order for order in orders}
        self.of_order: dict[str, list[Trace]] = defaultdict(list)
        self.of_trace: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.hints: dict[tuple[str, str], str] = {}
        for item in session.scalars(select(Trace).where(Trace.merchant_id == merchant_id)):
            if item.order_id in self.orders:
                self.of_order[item.order_id].append(item)
                self.of_trace[item.kind, item.fingerprint].append(item.order_id)
                self.hints[item.kind, item.fingerprint] = item.hint
        self._parent = {order_id: order_id for order_id in self.orders}
        for members in self.of_trace.values():
            if len(members) <= COMMON:
                for other in members[1:]:
                    self._parent[self._root(other)] = self._root(members[0])
        self.groups: dict[str, list[str]] = defaultdict(list)
        for order_id in self.orders:
            self.groups[self._root(order_id)].append(order_id)

    def _root(self, order_id: str) -> str:
        while self._parent[order_id] != order_id:
            self._parent[order_id] = self._parent[self._parent[order_id]]
            order_id = self._parent[order_id]
        return order_id

    def group(self, order_id: str) -> list[str]:
        return self.groups[self._root(order_id)]

    def score(self, order_id: str) -> dict[str, Any]:
        """0 to 100, with every point explained."""
        order = self.orders[order_id]
        members = [self.orders[i] for i in self.group(order_id)]
        traces = self.of_order[order_id]
        reasons: list[dict[str, Any]] = []

        def add(points: int, text: str) -> None:
            reasons.append({"points": points, "text": text})

        for one, many, points in (
            ("phone", "email", 30),
            ("device", "email", 30),
            ("device", "card", 35),
            ("email", "card", 25),
        ):
            for item in traces:
                if item.kind != one:
                    continue
                shared = self.of_trace[one, item.fingerprint]
                if len(shared) > COMMON:
                    continue
                others = {
                    t.fingerprint
                    for other in shared
                    for t in self.of_order[other]
                    if t.kind == many
                }
                if len(others) >= 3:
                    add(points, f"One {one} ({item.hint}) was used with {len(others)} {many}s")
        if any("throwaway" in item.hint for item in traces):
            add(15, "The email address is a throwaway")
        near = [m for m in members if abs(m.created_at - order.created_at) <= timedelta(hours=1)]
        if len(near) >= 5:
            add(20, f"{len(near)} connected orders within one hour")
        failed = [p for m in members for p in m.payments if p.status == "failed"]
        small = [m for m in members if m.amount <= 1000]
        if len(failed) >= 4:
            add(
                20,
                f"{len(failed)} failed payments in connected orders, as when cards are tried out",
            )
        elif len(small) >= 4:
            add(15, f"{len(small)} very small connected orders, as when cards are tried out")
        usual = median([o.amount for o in self.orders.values()] or [0])
        if len(self.orders) >= 20 and order.amount > 10 * usual:
            add(10, f"Ten times the usual amount of {money.show(int(usual), order.currency)}")
        score = min(100, sum(reason["points"] for reason in reasons))
        return {
            "order_id": order_id,
            "score": score,
            "level": "high" if score >= 60 else "medium" if score >= 30 else "low",
            "reasons": reasons,
            "connected_orders": len(members) - 1,
        }

    def picture(self, at_least: int = 2) -> dict[str, Any]:
        """The groups, as points and lines, the most suspicious first."""
        result = []
        for members in self.groups.values():
            if len(members) < at_least:
                continue
            scores = {i: self.score(i) for i in members}
            worst = max(scores.values(), key=lambda s: int(s["score"]))
            shared = [
                {"kind": kind, "id": print_[:12], "hint": self.hints[kind, print_], "orders": who}
                for (kind, print_), who in self.of_trace.items()
                if 2 <= len(who) <= COMMON and who[0] in scores
            ]
            result.append(
                {
                    "score": worst["score"],
                    "level": worst["level"],
                    "reasons": worst["reasons"],
                    "amount": sum(self.orders[i].amount for i in members),
                    "orders": [
                        {
                            "id": i,
                            "amount": self.orders[i].amount,
                            "status": self.orders[i].status,
                            "score": scores[i]["score"],
                        }
                        for i in members
                    ],
                    "shared": shared,
                }
            )
        result.sort(key=lambda g: (-g["score"], -len(g["orders"])))
        return {"groups": result[:50], "orders": len(self.orders)}
