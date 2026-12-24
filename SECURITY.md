# Security

## Report a problem

Please report it in private, through GitHub:

1. Open the **Security** tab of this repository.
2. Choose **Report a vulnerability**. [Direct link](https://github.com/karthikrshet/InvarPay/security/advisories/new)
3. Say what an attacker can do, and how to see it. `invarpay serve --demo` is a good place to show it.

Only the maintainer can read the report. You get an answer within 48 hours. Please do not open a public issue for it. If you like, you are named in the changelog when it is fixed.

Only the newest version gets fixes.

## What InvarPay protects against

| Somebody who | Is stopped by |
| --- | --- |
| sends a forged webhook | HMAC over the raw bytes, compared in constant time, with a secret for each merchant |
| sends an old webhook again | Nothing to stop: the same news twice changes nothing |
| pays ₹1 for an order of ₹2,499 | An order is only paid when enough money arrived. What the browser says does not count |
| clicks 20 times, or repeats a request | One lock for each merchant, and keys for repeated requests |
| has an account at another shop on the same server | Every query names the merchant. A test tries every address with the ids of somebody else |
| guesses passwords | Limits for each address and account, bcrypt, and the same answer for unknown accounts |
| reads the database | Gateway keys are encrypted with `SECRET_KEY`, API keys are stored as hashes, and the traces of an order as keyed fingerprints. Contacts are removed from webhooks. No card data arrives here at all. Notes on orders and the buyer of a cart are stored as they are |
| changes the database | The record shows which row, if the head was noted elsewhere |
| writes instructions to the AI into an order | The AI is not believed, cannot approve, and cannot move money ([how](docs/ai.md)) |
| has a stolen API key | Keys have single permissions, and none can approve a refund |

## What it does not protect against

- **Whoever has the server** has `SECRET_KEY`, and with it everything.
- **A rewritten record without a noted head.** Whoever may write to the database can compute a new chain. Note the head somewhere else.
- **Many servers.** The limits for requests are counted by each process on its own. Behind several processes, put a limit into the proxy.
- **A stolen session** works until it ends, by default 12 hours. Logging out only deletes it in the browser.
- **Second factor.** There is none for people yet.
- **Real money.** Live keys are refused in the code, and that should stay so until somebody else has reviewed it.
