"""The time and the random numbers, in one place, so that the lab can replay a run exactly."""

from __future__ import annotations

import random
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


class Replay:
    """A clock that moves only when told to, and a source of random numbers with a seed."""

    def __init__(self, start: datetime, seed: int) -> None:
        self.time = start
        self.random = random.Random(seed)

    def forward(self, **amount: float) -> None:
        self.time += timedelta(**amount)


_replay: ContextVar[Replay | None] = ContextVar("invarpay_replay", default=None)


@contextmanager
def replay(start: datetime | None = None, seed: int = 0) -> Iterator[Replay]:
    clock = Replay(start or datetime(2026, 12, 21, 4, 30, tzinfo=UTC), seed)
    token = _replay.set(clock)
    try:
        yield clock
    finally:
        _replay.reset(token)


def now() -> datetime:
    clock = _replay.get()
    if clock is None:
        return datetime.now(UTC)
    clock.time += timedelta(milliseconds=1)
    return clock.time


def new_id(kind: str) -> str:
    """An id such as pay_06f3k2..., which sorts by time and cannot be guessed."""
    clock = _replay.get()
    millis = int(now().timestamp() * 1000)
    noise = clock.random.getrandbits(80) if clock else secrets.randbits(80)
    number = (millis << 80) | noise
    text = ""
    for _ in range(26):
        text = _ALPHABET[number & 31] + text
        number >>= 5
    return f"{kind}_{text}"
