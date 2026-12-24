"""Razorpay, in test mode. A live key is refused, so no real money can move."""

from __future__ import annotations

from typing import Any

import httpx

from invarpay.errors import AnswerLost, InvarPayError, Refused
from invarpay.gateways import GatewayPayment, GatewayRefund, read_payment, read_refund

URL = "https://api.razorpay.com/v1"


class Razorpay:
    name = "razorpay"
    can_charge = False  # the customer pays on Razorpay's page

    def __init__(
        self, key_id: str, key_secret: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        if not key_id.startswith("rzp_test_"):
            raise InvarPayError("Only test keys are accepted. They start with rzp_test_")
        self.key_id = key_id
        self._client = httpx.Client(
            base_url=URL, auth=(key_id, key_secret), timeout=20, transport=transport
        )

    def _call(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        """
        A clear no is Refused. Everything else that is not a yes is AnswerLost: with a timeout or
        an error 500, Razorpay may have done it.
        """
        try:
            answer = self._client.request(method, path, **options)
        except httpx.HTTPError as error:
            raise AnswerLost(f"Razorpay did not answer ({type(error).__name__})") from error
        if answer.status_code == 429 or answer.status_code >= 500:
            raise AnswerLost(f"Razorpay answered with error {answer.status_code}")
        try:
            data = answer.json()
        except ValueError as error:
            raise AnswerLost("Razorpay sent something that is not JSON") from error
        if answer.status_code >= 400:
            problem = data.get("error") or {}
            raise Refused(
                problem.get("description") or f"Razorpay answered {answer.status_code}",
                problem.get("code") or "BAD_REQUEST_ERROR",
            )
        return dict(data)

    def create_order(self, amount: int, currency: str, receipt: str) -> str:
        order = self._call(
            "POST",
            "/orders",
            json={
                "amount": amount,
                "currency": currency,
                "receipt": receipt,
                "unique_receipt": True,  # asking again returns the same order
            },
        )
        return str(order["id"])

    def charge(self, order_id: str) -> GatewayPayment:
        raise Refused("With Razorpay the customer pays on the checkout page")

    def payments_of(self, order_id: str) -> list[GatewayPayment]:
        data = self._call("GET", f"/orders/{order_id}/payments")
        return [read_payment(item) for item in data.get("items", [])]

    def refund(self, payment_id: str, amount: int, key: str) -> GatewayRefund:
        data = self._call(
            "POST",
            f"/payments/{payment_id}/refund",
            json={"amount": amount, "receipt": key},
            headers={"X-Refund-Idempotency": key},
        )
        return read_refund(data)

    def refunds_of(self, payment_id: str) -> list[GatewayRefund]:
        data = self._call("GET", f"/payments/{payment_id}/refunds")
        return [read_refund(item) for item in data.get("items", [])]

    def settlement_rows(self, year: int, month: int, day: int | None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        while True:
            query = {"year": year, "month": month, "count": 1000, "skip": len(rows)}
            if day:
                query["day"] = day
            items = self._call("GET", "/settlements/recon/combined", params=query)["items"]
            rows += items
            if len(items) < 1000:
                return rows
