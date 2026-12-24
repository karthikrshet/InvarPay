"""Who is asking, what may they do, and are they asking too often?"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

import jwt
from fastapi import Depends, Header, Request

from invarpay.clock import now
from invarpay.errors import InvarPayError, NotAllowed
from invarpay.models import User
from invarpay.office import ROLES, Office


class NotLoggedIn(InvarPayError):
    status = 401


class TooMany(InvarPayError):
    status = 429


@dataclass(frozen=True)
class Caller:
    merchant_id: str
    actor: str  # as it appears in the record of events
    can: frozenset[str]
    person: bool
    role: str = ""


def session_token(office: Office, user: User) -> str:
    return jwt.encode(
        {
            "sub": user.id,
            "exp": now() + timedelta(minutes=office.settings.session_minutes),
            "aud": "invarpay",
        },
        office.key_text("sessions"),
        algorithm="HS256",
    )


def _person(office: Office, token: str) -> Caller:
    try:
        claims = jwt.decode(
            token,
            office.key_text("sessions"),
            algorithms=["HS256"],
            audience="invarpay",
            options={"require": ["exp", "sub", "aud"]},
        )
    except jwt.PyJWTError as error:
        raise NotLoggedIn("Your session has ended. Log in again") from error
    with office.db.read() as session:
        user = session.get(User, str(claims["sub"]))
    if user is None:
        raise NotLoggedIn("Your session has ended. Log in again")
    return Caller(
        user.merchant_id, f"person:{user.email}", frozenset(ROLES[user.role]), True, user.role
    )


def who(
    request: Request,
    authorization: Annotated[str, Header()] = "",
    x_api_key: Annotated[str, Header()] = "",
) -> Caller:
    office: Office = request.app.state.office
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    text = x_api_key or (token if token.startswith("ip_") else "")
    if text:
        key = office.find_key(text)
        if key is None:
            raise NotLoggedIn("This API key is not valid")
        kind = "agent" if "agent" in key.scopes else "key"
        return Caller(key.merchant_id, f"{kind}:{key.name}", frozenset(key.scopes), False)
    if scheme.lower() == "bearer" and token:
        return _person(office, token)
    raise NotLoggedIn("Log in, or send an API key in the header X-API-Key")


def may(permission: str) -> Any:
    """A route that needs this permission."""

    def check(caller: Annotated[Caller, Depends(who)]) -> Caller:
        if permission not in caller.can:
            raise NotAllowed(f"This needs the permission “{permission}”")
        return caller

    return Depends(check)


class Limiter:
    """
    So many requests in a sliding window. It counts inside this process: with several processes,
    every one of them allows the limit.
    """

    def __init__(self) -> None:
        self._seen: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, name: str, limit: int, seconds: float = 60) -> float:
        """Returns 0, or the number of seconds to wait."""
        time_ = time.monotonic()
        with self._lock:
            if len(self._seen) > 20_000:
                for key in [k for k, v in self._seen.items() if not v or v[-1] < time_ - seconds]:
                    del self._seen[key]
            hits = self._seen[name]
            while hits and hits[0] <= time_ - seconds:
                hits.popleft()
            if len(hits) >= limit:
                return max(1.0, hits[0] + seconds - time_)
            hits.append(time_)
            return 0


def address(request: Request) -> str:
    """The address of the caller. A header is believed only if a proxy of ours wrote it."""
    if request.app.state.office.settings.trust_proxy:
        chain = request.headers.get("x-forwarded-for", "").split(",")
        if chain[-1].strip():
            return str(chain[-1].strip())
    return request.client.host if request.client else "unknown"
