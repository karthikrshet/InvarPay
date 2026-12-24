# Run a server

## Docker

```bash
echo "SECRET_KEY=$(openssl rand -hex 32)" > .env
docker compose up --build
```

This starts PostgreSQL, the API with the console at <http://localhost:8000>, and a worker. The demo shop is on. Put `DEMO=0` into `.env` to leave it out.

**Sign up right away.** The first person who does owns the server. After that, sign-up is closed unless `ALLOW_SIGNUP=1`.

One container without PostgreSQL is enough for small things. It has the worker inside, and keeps a SQLite file in `/data`:

```bash
docker build -t invarpay .
docker run -p 127.0.0.1:8000:8000 -v invarpay:/data -e SECRET_KEY="$(openssl rand -hex 32)" -e DEMO=1 invarpay
```

`render.yaml` is a blueprint for Render, with PostgreSQL.

## Without Docker

```bash
uv sync
uv run invarpay serve --demo          # API and worker, http://localhost:8000/docs
cd apps/web && npm ci && npm run dev  # the console, http://localhost:3000
```

For the console at the same address, run `npm run build` there, and start the server with `CONSOLE_DIR=apps/web/out`.

## Settings

| Variable | | |
| --- | --- | --- |
| `SECRET_KEY` | needed | At least 32 characters. Sessions, stored gateway keys and fingerprints depend on it. If you lose it, Razorpay has to be connected again. |
| `DATABASE_URL` | `sqlite:///invarpay.db` | Or `postgresql://...` |
| `GATEWAY_DATABASE_URL` | | Where the sandbox keeps its own books. With SQLite, a second file by default |
| `DEMO` | `0` | A demo shop that everybody can enter |
| `ALLOW_SIGNUP` | `0` | More than one merchant |
| `CORS_ORIGINS` | | Addresses of a console that is hosted somewhere else |
| `TRUST_PROXY` | `0` | `1` if your own proxy sets `X-Forwarded-For` |
| `REQUESTS_PER_MINUTE` | `240` | For each caller, and for each process |
| `SESSION_MINUTES` | `720` | How long a login lasts |
| `CONSOLE_DIR` | | The built console. Set in the Docker image |
| `AI_PROVIDER` | | `openai`, `anthropic` or `google`. Empty: the built-in rules write the reports |
| `AI_MODEL`, `AI_API_KEY`, `AI_BASE_URL` | | The address is for servers with the API of OpenAI, such as Ollama |

## Before others can reach it

- Put it behind HTTPS. Logins are sent as a token.
- Take PostgreSQL if more than one process writes.
- Back up the database **and** `SECRET_KEY`.
- Note the head of the record regularly, outside of the server. The console shows it on the page "Record".
- `/health` says that the process runs, `/health/ready` that the database answers.

## Updates

The server creates its tables on an empty database. If a new version needs other tables, it refuses to start and says so. Then make a backup, and run:

```bash
alembic upgrade head
```

There is no way from a database of version 0.1 to 1.0. See the [changelog](../CHANGELOG.md).
