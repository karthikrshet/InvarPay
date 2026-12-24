"""
What a payment can be, and how news about it is combined.

News from a gateway arrives late, twice and in the wrong order. So the order of arrival decides
nothing here. Every status has a rank, and the higher rank wins. Combining is therefore

    commutative   merge(a, b) == merge(b, a)
    associative   merge(merge(a, b), c) == merge(a, merge(b, c))
    idempotent    merge(a, a) == a

and any delivery of the same news, in any order and any number of times, ends in the same status.
`tests/test_basics.py` checks this for every possible combination.

"failed" ranks below "authorized" and "captured" on purpose: Razorpay keeps asking the bank for up
to three days after a payment timed out, and such a payment can still succeed.
"""

from __future__ import annotations

from enum import StrEnum


class Status(StrEnum):
    INITIATED = "initiated"  # we asked, and nothing is known yet
    UNKNOWN = "unknown"  # the answer got lost: it may have worked
    PENDING = "pending"  # the gateway knows it, and waits for the bank
    FAILED = "failed"  # the gateway says no; the bank may still say yes later
    AUTHORIZED = "authorized"  # the money is reserved
    CAPTURED = "captured"  # the money moved


RANK = {
    Status.INITIATED: 0,
    Status.UNKNOWN: 1,
    Status.PENDING: 2,
    Status.FAILED: 3,
    Status.AUTHORIZED: 4,
    Status.CAPTURED: 5,
}

# As long as a payment is one of these, nobody may charge again
OPEN = frozenset({Status.INITIATED, Status.UNKNOWN, Status.PENDING, Status.AUTHORIZED})

_RAZORPAY = {
    "created": Status.PENDING,
    "authorized": Status.AUTHORIZED,
    "captured": Status.CAPTURED,
    "refunded": Status.CAPTURED,  # it was captured first; refunds are counted separately
    "failed": Status.FAILED,
}


def merge(known: Status, news: Status) -> Status:
    return news if RANK[news] > RANK[known] else known


def from_gateway(status: str) -> Status:
    """Translate the word of the gateway. A word we do not know is not a failure."""
    return _RAZORPAY.get(status.lower(), Status.UNKNOWN)
