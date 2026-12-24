"""What can go wrong, in the words the user gets to read."""

from __future__ import annotations


class InvarPayError(Exception):
    """A request that cannot be done. The text says why, and what to do about it."""

    status = 400


class NotFound(InvarPayError):
    status = 404


class Conflict(InvarPayError):
    status = 409


class NotAllowed(InvarPayError):
    status = 403


class BadSignature(InvarPayError):
    status = 400


class GatewayError(InvarPayError):
    """The payment gateway did not do what was asked."""

    status = 502


class AnswerLost(GatewayError):
    """No answer came back. The gateway may have done it, or not. Never treat this as a failure."""


class Refused(GatewayError):
    """The gateway answered, and the answer was no. Nothing happened."""

    def __init__(self, message: str, code: str = "BAD_REQUEST_ERROR") -> None:
        super().__init__(message)
        self.code = code


class Unbalanced(InvarPayError):
    """A journal entry whose two sides differ. It is never written."""

    status = 500
