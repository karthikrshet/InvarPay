# The scanner

```bash
invarpay scan ./my-shop                      # exit code 1 if something was found
invarpay scan ./my-shop --sarif found.sarif  # for GitHub code scanning
```

It reads Python through its syntax tree, and JavaScript and TypeScript through patterns, which is less exact. It never runs your code, and sends it nowhere.

In GitHub Actions:

```yaml
- uses: karthikrshet/InvarPay@main
  with:
    path: src
    sarif: found.sarif
```

If a finding is wrong, say why in the line:

```python
gateway.charge(order_id, amount)  # invarpay: ignore[PAY002] the gateway has no such field
```

## The rules

<!-- measured: scanner -->
### PAY001: Charges again after a timeout

A timeout does not say that the payment failed. The bank may have taken the money already, and the second call takes it again. Remember the payment as unknown, ask the gateway what happened, and only then decide.

```python
# found
for attempt in range(3):
    try:
        payment = gateway.charge(order_id, amount)
        break
    except Timeout:
        continue
```

```python
# fine
try:
    payment = gateway.charge(order_id, amount, idempotency_key=order_id)
except Timeout:
    mark_unknown(order_id)
```

### PAY002: Calls a timeout a failure

The order says failed while the money is gone. The customer pays again, or complains. Use a status of its own for “we do not know”, and check it later.

```python
# found
try:
    payment = gateway.charge(order_id, amount, idempotency_key=order_id)
except Timeout:
    order.status = "failed"
```

```python
# fine
try:
    payment = gateway.charge(order_id, amount, idempotency_key=order_id)
except Timeout:
    order.status = "unknown"
```

### PAY003: Believes a webhook without checking its signature

Anybody who knows the address can send “payment captured” and get the goods. Compute the HMAC over the raw body, and compare it before reading anything.

```python
# found
@app.post("/webhook")
def webhook(request):
    event = request.json()
    ship(event['order_id'])
```

```python
# fine
@app.post("/webhook")
def webhook(request):
    verify_signature(request.body, request.headers['x-signature'])
    event = request.json()
    ship(event['order_id'])
```

### PAY004: Compares a signature with ==

The comparison stops at the first wrong character. Its duration tells an attacker how much of a guess was right. Use hmac.compare_digest, or crypto.timingSafeEqual in JavaScript.

```python
# found
if expected == signature:
    accept()
```

```python
# fine
if hmac.compare_digest(expected, signature):
    accept()
```

### PAY005: Checks the signature over JSON that was parsed and written again

Spaces and the order of keys change, so honest webhooks fail. People then switch the check off. Take the raw bytes of the request.

```python
# found
expected = hmac.new(secret, json.dumps(event).encode(), sha256).hexdigest()
```

```python
# fine
expected = hmac.new(secret, raw_body, sha256).hexdigest()
```

### PAY006: Money as a floating-point number

int(19.99 * 100) is 1998. One paisa is missing, and the books never agree again. Count in paise, as whole numbers. Read text with Decimal.

```python
# found
paise = int(amount * 100)
```

```python
# fine
paise = int(Decimal(amount) * 100)
```

### PAY007: Moves money without an idempotency key

If the answer gets lost, there is no safe way to ask again. Send a key that stays the same for the same intention, such as your own refund id.

```python
# found
client.payment.refund(payment_id, {"amount": amount})
```

```python
# fine
client.payment.refund(payment_id, {"amount": amount, "receipt": refund_id})
```

### PAY008: A secret in the source code

Everybody who can read the repository can move money, for ever. Read it from the environment, and replace the one that was published.

```python
# found
RAZORPAY_KEY_SECRET = "Zk3hT9qLw2VbN8xR"
```

```python
# fine
RAZORPAY_KEY_SECRET = os.environ["RAZORPAY_KEY_SECRET"]
```

### PAY009: Card data in a log

Logs are copied, kept and read by many. A CVV must not be stored at all. Log the id of the payment instead.

```python
# found
logger.info("paying with %s", card_number)
```

```python
# fine
logger.info("paying with %s", payment_id)
```

### PAY010: Takes “captured” for “paid in full”

The amount on a checkout page can be changed. ₹1 is captured just as well as ₹2,499. Compare amount and currency with your own order.

```python
# found
def on_webhook(raw, signature):
    verify_signature(raw, signature)
    event = json.loads(raw)
    if event["event"] == "payment.captured":
        ship(event)
```

```python
# fine
def on_webhook(raw, signature):
    verify_signature(raw, signature)
    event = json.loads(raw)
    if event["event"] == "payment.captured":
        if event["amount"] == order.amount:
            ship(event)
```
<!-- /measured -->
