# Connect a shop

You need a running server ([how](run-a-server.md)). The first person who signs up owns it. All addresses are listed at `/docs` on your server.

## 1. A key

In the console: Settings, "Create the key". Or give the key only what it needs:

<!-- measured: permissions -->
| Permission | What it allows |
| --- | --- |
| `read` | See orders, payments, books and reports |
| `orders` | Create orders and start payments |
| `propose` | Propose refunds and retries, which a person has to approve |
| `settlements` | Import settlement reports and bank credits |
| `shop` | Fill carts and ask buyers for confirmation |
| `agent` | Marks the key as one of an AI: it may only propose refunds that are owed |
<!-- /measured -->

The key is shown once. Send it as `X-API-Key`.

## 2. An order, and a payment

Amounts are in paise, as whole numbers. The `Idempotency-Key` is your own, for example the number of the order. If your program sends the same request again, it gets the same answer, and nothing happens twice.

```bash
curl -X POST http://localhost:8000/v1/orders \
  -H "X-API-Key: $KEY" -H "Idempotency-Key: order-1001" -H "Content-Type: application/json" \
  -d '{"amount": 249900, "reference": "1001", "description": "Mysore silk scarf"}'

curl -X POST http://localhost:8000/v1/orders/ord_.../pay \
  -H "X-API-Key: $KEY" -H "Idempotency-Key: pay-1001-1"
```

A second `pay` gives **409** as long as the first payment is not decided. That is the point. Show the customer "we are checking", and ask again later:

```bash
curl -X POST http://localhost:8000/v1/orders/ord_.../check -H "X-API-Key: $KEY"
```

Ship when the order says `"status": "paid"`, and not when your page heard "success".

## 3. Razorpay, in test mode

1. In the Razorpay dashboard, switch to test mode, and create an API key.
2. Turn on automatic capture. Otherwise payments stay `authorized`, and Razorpay gives the money back after some days.
3. In the InvarPay console, open Settings, and enter the key and a webhook secret of at least 12 characters. A key that starts with `rzp_live_` is refused.
4. The console now shows the address for webhooks. Add it in the Razorpay dashboard with the same secret, and choose the events `payment.authorized`, `payment.captured`, `payment.failed`, `refund.processed` and `refund.failed`.

The customer pays on Razorpay's own page, so InvarPay never sees a card. The answer to `pay` has all that the page needs:

```js
const { amount, checkout } = await startPayment(); // your server calls /v1/orders/{id}/pay
new Razorpay({
  key: checkout.key_id,
  order_id: checkout.order_id,
  amount,
  handler: () => askMyServer(), // your server calls /v1/orders/{id}/check
}).open();
```

The answer in the browser is not proof of anything, so InvarPay does not use it. It asks Razorpay.

If webhooks do not arrive, for example because your server runs at home, everything still works. The worker asks.

## 4. Refunds

```bash
curl -X POST http://localhost:8000/v1/proposals \
  -H "X-API-Key: $KEY" -H "Idempotency-Key: refund-1001" -H "Content-Type: application/json" \
  -d '{"action": "refund", "payment_id": "pay_...", "amount": 50000, "reason": "One scarf was damaged"}'
```

A key can only propose. A person says yes in the console within three days. Then the rules are checked again, and the refund is sent.

## 5. Settlements

- `POST /v1/settlements/fetch` with `{"year": 2026, "month": 12, "day": 24}` gets the report from Razorpay.
- `POST /v1/settlements/import` takes the CSV or JSON as text.
- `POST /v1/settlements/bank` with `{"utr": "...", "amount": 123400}` says what really arrived at the bank.

## 6. Connected orders

Send `traces` with an order, and orders with the same phone, device or card are found:

```json
{ "amount": 90300, "traces": { "email": "a@example.com", "phone": "9000012345", "device": "7f3a" } }
```

Only fingerprints made with your `SECRET_KEY` and the last characters are kept. The score blocks nobody. It lists reasons.
