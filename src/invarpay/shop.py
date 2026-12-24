"""
A shop in which an AI agent can buy, and cannot buy on its own.

The agent fills a cart and asks for confirmation. A code goes to the buyer's phone, and never into
an answer that the agent can see. The code belongs to exactly this cart: another item, another
number or another price, and it is worth nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from invarpay import audit, money
from invarpay.clock import new_id, now
from invarpay.desk import Desk
from invarpay.errors import Conflict, InvarPayError, NotAllowed, NotFound
from invarpay.models import Cart, Message, Order, Product

CODE_LASTS = timedelta(minutes=10)
TRIES = 5


class Shop:
    def __init__(self, desk: Desk, secret: str) -> None:
        self.desk = desk
        self.db = desk.db
        self.merchant_id = desk.merchant_id
        self._secret = secret.encode()

    def products(self) -> list[Product]:
        with self.db.read() as session:
            return list(
                session.scalars(
                    select(Product)
                    .where(Product.merchant_id == self.merchant_id)
                    .order_by(Product.name)
                )
            )

    def _cart(self, session: Session, cart_id: str) -> Cart:
        cart = session.scalar(
            select(Cart).where(Cart.id == cart_id, Cart.merchant_id == self.merchant_id)
        )
        if cart is None:
            raise NotFound("There is no such cart")
        return cart

    def fill(self, buyer: str, items: list[dict[str, Any]], actor: str, cart_id: str = "") -> Cart:
        """Set what is in the cart. Prices come from the shop, never from the caller."""
        if not items:
            raise InvarPayError("The cart is empty")
        with self.desk.tx() as session:
            wanted: dict[str, int] = {}
            for item in items:
                quantity = item.get("quantity", 1)
                if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
                    raise InvarPayError("The quantity has to be a whole number above zero")
                name = str(item.get("product_id", ""))
                wanted[name] = wanted.get(name, 0) + quantity
            lines = []
            for product_id, quantity in wanted.items():
                product = session.scalar(
                    select(Product).where(
                        Product.id == product_id, Product.merchant_id == self.merchant_id
                    )
                )
                if product is None:
                    raise NotFound(f"There is no product {product_id[:40]}")
                if product.stock < quantity:
                    raise Conflict(f"Only {product.stock} of “{product.name}” are left")
                lines.append(
                    {
                        "product_id": product.id,
                        "name": product.name,
                        "price": product.price,
                        "quantity": quantity,
                    }
                )
            if cart_id:
                cart = self._cart(session, cart_id)
                if cart.status == "ordered":
                    raise Conflict("This cart was ordered already")
                if cart.buyer != buyer:
                    raise NotAllowed("This cart belongs to somebody else")
            else:
                cart = Cart(id=new_id("cart"), merchant_id=self.merchant_id, buyer=buyer, items=[])
                session.add(cart)
            # Whatever was confirmed before is not what is in the cart now
            cart.items, cart.status, cart.code_hash, cart.code_tries = lines, "open", "", 0
            session.flush()
            audit.record(
                session, self.merchant_id, actor, "cart.filled", cart=cart.id, total=total(cart)
            )
            return cart

    def ask(self, cart_id: str, actor: str) -> Cart:
        """Send the buyer a code. The caller only learns that it was sent."""
        code = f"{secrets.randbelow(1_000_000):06d}"
        with self.desk.tx() as session:
            cart = self._cart(session, cart_id)
            if cart.status == "ordered":
                raise Conflict("This cart was ordered already")
            cart.status, cart.code_tries = "asked", 0
            cart.code_hash = self._seal(cart, code)
            cart.code_expires_at = now() + CODE_LASTS
            what = ", ".join(f"{i['quantity']} × {i['name']}" for i in cart.items)
            session.add(
                Message(
                    id=new_id("msg"),
                    merchant_id=self.merchant_id,
                    cart_id=cart.id,
                    recipient=cart.buyer,
                    text=f"{code} is your code to buy {what} for "
                    f"{money.show(total(cart), cart.currency)}. Only give it away if you want "
                    "exactly this.",
                )
            )
            audit.record(session, self.merchant_id, actor, "cart.asked", cart=cart.id)
            return cart

    def _seal(self, cart: Cart, code: str) -> str:
        """The code together with everything it is worth."""
        content = json.dumps([cart.id, cart.buyer, cart.items, cart.currency, code])
        return hmac.new(self._secret, content.encode(), hashlib.sha256).hexdigest()

    def buy(self, cart_id: str, code: str, actor: str) -> Order:
        """With the right code: take the goods from the shelf, and make an order."""
        problem = ""
        with self.desk.tx() as session:
            cart = self._cart(session, cart_id)
            if cart.status == "ordered" and cart.order_id:
                raise Conflict("This cart was ordered already")
            if cart.status == "confirmed":
                pass  # a crash right after the confirmation: finish what was started
            elif cart.status != "asked" or not cart.code_expires_at:
                raise Conflict("Ask the buyer first")
            elif cart.code_expires_at <= now():
                cart.status = "open"
                problem = "The code has expired. Ask the buyer again"
            elif cart.code_tries >= TRIES:
                problem = "Too many wrong codes. Ask the buyer again"
            elif not hmac.compare_digest(self._seal(cart, code.strip()), cart.code_hash):
                cart.code_tries += 1
                problem = "This is not the code that the buyer got"
                audit.record(
                    session,
                    self.merchant_id,
                    actor,
                    "cart.wrong-code",
                    cart=cart.id,
                    tries=cart.code_tries,
                )
            else:
                for item in cart.items:
                    product = session.scalar(
                        select(Product).where(Product.id == item["product_id"])
                    )
                    if product is None or product.stock < item["quantity"]:
                        raise Conflict(f"“{item['name']}” was sold in the meantime")
                    if product.price != item["price"]:
                        raise Conflict(f"The price of “{item['name']}” has changed. Fill it again")
                    product.stock -= item["quantity"]
                cart.status, cart.code_hash = "confirmed", ""
                audit.record(
                    session,
                    self.merchant_id,
                    f"buyer:{cart.buyer}",
                    "cart.confirmed",
                    cart=cart.id,
                    total=total(cart),
                )
            amount, currency = total(cart), cart.currency
            names = ", ".join(i["name"] for i in cart.items)
        if problem:
            raise NotAllowed(problem)
        order = self.desk.create_order(
            amount,
            currency,
            key=f"cart:{cart_id}",
            actor=actor,
            reference=cart_id,
            description=names[:255],
        )
        with self.desk.tx() as session:
            cart = self._cart(session, cart_id)
            cart.status, cart.order_id = "ordered", order.id
        return order


def total(cart: Cart) -> int:
    return sum(int(item["price"]) * int(item["quantity"]) for item in cart.items)
