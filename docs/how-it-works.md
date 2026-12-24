# How it works

InvarPay has one rule from which the others follow: **what is not known is written down as not known.** Most double charges come from code that treats a timeout as a failure.

## A payment

```mermaid
flowchart LR
  A[Write down what we want to do] --> B[Ask the gateway]
  B -- it answers --> D[One place that takes news]
  B -- the answer gets lost --> C[unknown]
  C -- ask what happened --> D
  W[Webhook] --> D
  D --> E[Status, books and record in one transaction]
```

1. The intention is committed **before** the gateway is asked. If the server dies in between, the row is there, and the worker asks what became of it.
2. "The gateway said no" and "nobody said anything" are two different errors in the code. Only the first one makes a payment `failed`.
3. An answer, a webhook and a check all end up in the same function. It does not matter who was first.

## States

Every state has a rank, and the higher one wins: `initiated`, `unknown`, `pending`, `failed`, `authorized`, `captured`. So webhooks may arrive late, twice, or in the wrong order, and the end is the same. `failed` can still become `captured`, because Razorpay goes on asking the bank for up to three days.

Refunds are counted, not turned into a state of the payment. An order is `paid` when enough money has arrived. If too little arrives, it is not paid, and there is an incident.

## When it asks the gateway

The worker looks every 10 seconds for payments that are due. The first check comes after 30 seconds. The next ones come after half of the time that has passed, at most 6 hours later, for 84 hours. If the gateway does not know a payment after 15 minutes, it never arrived there, and the order may be paid again.

The state of the work is in the tables, not in a queue. A crash loses nothing, and several workers are fine.

## One change at a time

All changes for a merchant take a lock on the merchant first. So 20 clicks at the same moment make one charge. CI tries this on PostgreSQL ten times with every change. It also means that the changes of one merchant do not run in parallel, which is a limit for very large shops.

Orders, payments and proposals need an `Idempotency-Key`. The same key gives the same answer. The same key with other content is refused.

## The books

| Account | | |
| --- | --- | --- |
| 1010 | Bank | What the bank confirmed |
| 1020 | Gateway | What the gateway holds |
| 1030 | On its way | In a settlement, not seen at the bank yet |
| 1040 | GST | On fees, can be claimed back |
| 2020 | Owed to customers | Paid twice, or too much |
| 2090 | Unexplained | Money that belongs to no order |
| 4010 | Sales | |
| 4020 | Refunds | |
| 5010 | Fees | |
| 5090 | Adjustments | |

Every entry has two equal sides, or it is refused. Amounts are whole numbers of paise. There are no decimals anywhere, and the scanner checks that in CI.

## Settlements

A settlement report is compared row by row with the books: is the payment known, is the amount right, is the fee what was agreed, and has the row been settled before? The bank credit is compared with the sum. What does not fit becomes an incident, and its money goes to "unexplained" until somebody knows better. Importing a report twice changes nothing.

## The record

Every event holds the SHA-256 of its content and of the event before it. `POST /v1/audit/verify` computes all of them again, and names the first one that is wrong. The events are also leaves of a Merkle tree (as in RFC 6962), so one event can be proven without showing the others:

```bash
invarpay proof proof.json
```

Whoever can write to the database can also compute a whole new chain. For that there is the *head*, a number of events and one hash. Note it somewhere else, for example in an email to yourself. If you send it along with `verify`, a rewritten history shows.

## The lab

`src/invarpay/lab` holds the 15 stories, the storm and the bad AIs. They use the real code with a clock that can be moved. The judge is the gateway: its books say how often a customer was really charged. To see whether the lab would notice mistakes at all, InvarPay was broken in five ways on purpose, such as "a timeout is a failure" and "the last webhook wins". Each of them was found. `tests/test_lab.py` keeps doing that.
