# Contributing

You need [uv](https://docs.astral.sh/uv/), and Node 22 for the console.

```bash
uv sync
uv run pytest                                   # about 2 minutes
uv run ruff check . && uv run ruff format . && uv run mypy
uv run invarpay serve --demo                    # http://localhost:8000/docs
cd apps/web && npm ci && npm run dev            # http://localhost:3000
```

With PostgreSQL: `INVARPAY_TEST_POSTGRES=postgresql://... uv run pytest tests/test_api.py tests/test_programs.py`. That database is emptied.

## Where things are

| | |
| --- | --- |
| `desk.py` | Orders, payments, refunds, checks. Nothing else changes a payment |
| `gate.py` | Which action with money is allowed |
| `ledger.py`, `settlements.py`, `audit.py` | Books, reports, record |
| `gateways/` | The sandbox, and Razorpay |
| `investigator/` | Evidence, model, and the check of what it wrote |
| `scan/` | The code scanner |
| `lab/` | Stories, storm, bad AIs, and the demo page |
| `api/`, `cli.py`, `mcp_server.py` | Three ways in. They contain no rules about money |
| `apps/web/` | The console, a static site |

## Rules that are not up for discussion

1. Unknown is not failed.
2. The intention is committed before the gateway is asked.
3. Money is a whole number of paise. No decimals, also not for a moment.
4. Only `desk.py` changes a payment, and only `ledger.py` writes entries.
5. An AI never approves, and nothing that a stranger wrote decides anything.

## A pull request

- Something about money needs a story or a test that fails without your change.
- Run `uv run invarpay storm --runs 200` and `uv run invarpay selftest`.
- If you change a table: `uv run alembic revision --autogenerate -m "what"`, and set `SCHEMA` in `models.py`.
- Numbers and tables in the documents come from the code: `uv run python scripts/readme.py`.
- A new scanner rule needs a wrong and a right example in `scan/rules.py`. They are tests at the same time.
