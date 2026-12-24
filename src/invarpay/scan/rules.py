"""
The rules, each with an example that has the mistake and one that does not. The tests run every
rule against its own examples, and the documentation is written from this list.
"""

from __future__ import annotations

from typing import NamedTuple


class Rule(NamedTuple):
    id: str
    title: str
    why: str
    fix: str
    bad: str
    good: str


RULES: dict[str, Rule] = {
    rule.id: rule
    for rule in (
        Rule(
            "PAY001",
            "Charges again after a timeout",
            "A timeout does not say that the payment failed. The bank may have taken the money "
            "already, and the second call takes it again.",
            "Remember the payment as unknown, ask the gateway what happened, and only then decide.",
            "for attempt in range(3):\n"
            "    try:\n"
            "        payment = gateway.charge(order_id, amount)\n"
            "        break\n"
            "    except Timeout:\n"
            "        continue\n",
            "try:\n"
            "    payment = gateway.charge(order_id, amount, idempotency_key=order_id)\n"
            "except Timeout:\n"
            "    mark_unknown(order_id)\n",
        ),
        Rule(
            "PAY002",
            "Calls a timeout a failure",
            "The order says failed while the money is gone. The customer pays again, or complains.",
            "Use a status of its own for “we do not know”, and check it later.",
            "try:\n"
            "    payment = gateway.charge(order_id, amount, idempotency_key=order_id)\n"
            "except Timeout:\n"
            '    order.status = "failed"\n',
            "try:\n"
            "    payment = gateway.charge(order_id, amount, idempotency_key=order_id)\n"
            "except Timeout:\n"
            '    order.status = "unknown"\n',
        ),
        Rule(
            "PAY003",
            "Believes a webhook without checking its signature",
            "Anybody who knows the address can send “payment captured” and get the goods.",
            "Compute the HMAC over the raw body, and compare it before reading anything.",
            '@app.post("/webhook")\n'
            "def webhook(request):\n"
            "    event = request.json()\n"
            "    ship(event['order_id'])\n",
            '@app.post("/webhook")\n'
            "def webhook(request):\n"
            "    verify_signature(request.body, request.headers['x-signature'])\n"
            "    event = request.json()\n"
            "    ship(event['order_id'])\n",
        ),
        Rule(
            "PAY004",
            "Compares a signature with ==",
            "The comparison stops at the first wrong character. Its duration tells an attacker how "
            "much of a guess was right.",
            "Use hmac.compare_digest, or crypto.timingSafeEqual in JavaScript.",
            "if expected == signature:\n    accept()\n",
            "if hmac.compare_digest(expected, signature):\n    accept()\n",
        ),
        Rule(
            "PAY005",
            "Checks the signature over JSON that was parsed and written again",
            "Spaces and the order of keys change, so honest webhooks fail. People then switch the "
            "check off.",
            "Take the raw bytes of the request.",
            "expected = hmac.new(secret, json.dumps(event).encode(), sha256).hexdigest()\n",
            "expected = hmac.new(secret, raw_body, sha256).hexdigest()\n",
        ),
        Rule(
            "PAY006",
            "Money as a floating-point number",
            "int(19.99 * 100) is 1998. One paisa is missing, and the books never agree again.",
            "Count in paise, as whole numbers. Read text with Decimal.",
            "paise = int(amount * 100)\n",
            "paise = int(Decimal(amount) * 100)\n",
        ),
        Rule(
            "PAY007",
            "Moves money without an idempotency key",
            "If the answer gets lost, there is no safe way to ask again.",
            "Send a key that stays the same for the same intention, such as your own refund id.",
            'client.payment.refund(payment_id, {"amount": amount})\n',
            'client.payment.refund(payment_id, {"amount": amount, "receipt": refund_id})\n',
        ),
        Rule(
            "PAY008",
            "A secret in the source code",
            "Everybody who can read the repository can move money, for ever.",
            "Read it from the environment, and replace the one that was published.",
            'RAZORPAY_KEY_SECRET = "Zk3hT9qLw2VbN8xR"\n',
            'RAZORPAY_KEY_SECRET = os.environ["RAZORPAY_KEY_SECRET"]\n',
        ),
        Rule(
            "PAY009",
            "Card data in a log",
            "Logs are copied, kept and read by many. A CVV must not be stored at all.",
            "Log the id of the payment instead.",
            'logger.info("paying with %s", card_number)\n',
            'logger.info("paying with %s", payment_id)\n',
        ),
        Rule(
            "PAY010",
            "Takes “captured” for “paid in full”",
            "The amount on a checkout page can be changed. ₹1 is captured just as well as ₹2,499.",
            "Compare amount and currency with your own order.",
            "def on_webhook(raw, signature):\n"
            "    verify_signature(raw, signature)\n"
            "    event = json.loads(raw)\n"
            '    if event["event"] == "payment.captured":\n'
            "        ship(event)\n",
            "def on_webhook(raw, signature):\n"
            "    verify_signature(raw, signature)\n"
            "    event = json.loads(raw)\n"
            '    if event["event"] == "payment.captured":\n'
            '        if event["amount"] == order.amount:\n'
            "            ship(event)\n",
        ),
    )
}
