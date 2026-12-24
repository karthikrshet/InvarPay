"""
A payment integration as it is usually written. This is what the lab compares InvarPay with.

It is not a straw man. It works on a good day, it does not ship an order twice, and it survives a
repeated "captured" webhook. Its shortcuts are those of many tutorials: it tries again after a
network error, does not check the signature, and believes that captured means paid in full.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from invarpay.clock import new_id
from invarpay.errors import AnswerLost, Refused
from invarpay.gateways.sandbox import Sandbox, Webhook


@dataclass
class UsualOrder:
    id: str
    amount: int
    status: str = "open"
    payment_id: str = ""


class UsualIntegration:
    def __init__(self, gateway: Sandbox) -> None:
        self.gateway = gateway
        self.orders: dict[str, UsualOrder] = {}
        self.revenue = 0
        self.shipped: list[str] = []
        self.receipts: dict[str, str] = {}  # gateway order -> our order

    def create_order(self, order_id: str, amount: int) -> UsualOrder:
        self.orders[order_id] = UsualOrder(order_id, amount)
        return self.orders[order_id]

    def checkout(self, order_id: str) -> str:
        """Every checkout creates an order at the gateway, with a new receipt."""
        receipt = f"{order_id}/{new_id('try')[-6:]}"
        gateway_id = self.gateway.create_order(self.orders[order_id].amount, "INR", receipt)
        self.receipts[gateway_id] = order_id
        return gateway_id

    def pay(self, order_id: str) -> None:
        order = self.orders[order_id]
        for _ in range(3):
            try:
                payment = self.gateway.charge(self.checkout(order_id))
            except AnswerLost:
                continue  # "network error, try again"
            except Refused:
                break
            if payment.status == "captured":
                self._paid(order, payment.id, payment.amount)
                return
            break
        order.status = "failed"

    def _paid(self, order: UsualOrder, payment_id: str, amount: int) -> None:
        if order.status == "paid":
            return
        order.status, order.payment_id = "paid", payment_id
        self.revenue += amount
        self.shipped.append(order.id)

    def webhook(self, webhook: Webhook) -> None:
        event = json.loads(webhook.body)
        entity = event["payload"]["payment"]["entity"]
        order = self.orders.get(self.receipts.get(entity["order_id"], ""))
        if order is None:
            return
        if event["event"] == "payment.captured":
            self._paid(order, entity["id"], entity["amount"])
        elif event["event"] == "payment.failed":
            order.status = "failed"
        elif event["event"] == "refund.processed":
            self.revenue -= event["payload"]["refund"]["entity"]["amount"]

    def refund(self, order_id: str, amount: int) -> None:
        for _ in range(3):
            try:
                self.gateway.refund(self.orders[order_id].payment_id, amount, new_id("refund"))
            except AnswerLost:
                continue
            except Refused:
                return
            return
