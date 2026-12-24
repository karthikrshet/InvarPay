# Changelog

## 1.0.0

A new program under the old name. The first version described a lot, and most of it did not work. This is what was found when it was run as its README said, because the same mistakes are easy to make.

### What was wrong in 0.1

- **The first command crashed.** `cp .env.example .env` made a file that the server could not read. A package was missing, the worker stopped at once, and the installed command and the Python SDK could not start.
- **Creating a payment gave error 500**, and so did creating an invoice.
- **The AI investigator** failed for every payment that existed. For payments that did not exist it wrote a report with invented evidence.
- **"The record is valid"** was the answer even after every row had been forged and three of five deleted.
- **Reconciliation** called everything reconciled, for any bank reference and an amount of one paisa. "Balanced" was a fixed value in the code.
- **Without a login, everybody had all rights** unless a variable was set.
- **The gateway's answer could be made up.** To resolve an unknown payment, the caller told the server what the gateway had said.
- **The code scanner read any folder of the server** that somebody named.
- **An AI could confirm its own shopping cart**, and buy the same cart twice.
- **The console showed invented numbers** when the server was off, and checked the record itself, without the server.
- Two security tests only searched the source text for words, and one was `assert True`.

### What is new

- Payments, refunds and settlements that survive lost answers, crashes, double clicks and webhooks in any order, with one place that changes a payment.
- Double-entry books for each merchant, a comparison with the settlement report and the bank, and an answer to "where is the money?".
- A record with a hash chain and proofs for single events, checked by the server, by `invarpay proof`, and by the browser on the demo page.
- An investigator whose claims are checked against the evidence, a gate with seven rules, and decisions by a person.
- A lab: 15 stories, random storms, seven bad AIs, and a self-test that shows that the tests would notice.
- A scanner with 10 rules for Python, JavaScript and TypeScript, with SARIF, and as a GitHub Action.
- An MCP server with 14 tools, all of which work, and a shop for agents in which only the buyer can say yes.
- Connected orders with reasons instead of a secret score.
- A new console that shows only what the server says.
- Razorpay in test mode, with stored keys encrypted. SQLite or PostgreSQL. One Docker image.

### What is gone

- The databases of 0.1 cannot be used.
- The Python and TypeScript SDKs, the empty UI package, the examples, `Makefile`, `Procfile` and the pnpm workspace. The API is described at `/docs` on your server, and clients can be generated from `/openapi.json`.
- Invoices.
- Disputes. They were in a table of features, and nothing in the code dealt with them.

## 0.1.0

The first version.
