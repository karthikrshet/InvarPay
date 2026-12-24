"""One world per test: a merchant, the sandbox gateway, and a clock that only the test moves."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from invarpay.api import create_app
from invarpay.clock import replay
from invarpay.config import Settings, database_url
from invarpay.db import Database
from invarpay.gateways.sandbox import Books
from invarpay.lab.world import World
from invarpay.models import Base

POSTGRES = database_url(os.environ.get("INVARPAY_TEST_POSTGRES", ""))


@pytest.fixture
def world() -> Iterator[World]:
    with replay(seed=3) as clock:
        made = World(clock)
        yield made
        made.close()


@pytest.fixture
def url(tmp_path: Path) -> str:
    """SQLite, or an empty PostgreSQL database if there is one to test with."""
    if not POSTGRES:
        return f"sqlite:///{tmp_path / 'test.db'}"
    database = Database(POSTGRES)
    Base.metadata.drop_all(database.engine)
    Books.metadata.drop_all(database.engine)
    with database.tx() as session:
        session.execute(text("DROP TABLE IF EXISTS alembic_version"))
    database.close()
    return POSTGRES


@pytest.fixture
def settings(url: str) -> Settings:
    return Settings(database_url=url, secret_key="t" * 40, requests_per_minute=100_000)


class Api:
    """A client that knows how to log in."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.office = client.app.state.office  # type: ignore[attr-defined]
        self.headers: dict[str, str] = {}

    def __call__(self, method: str, path: str, body: Any = None, **headers: str) -> Any:
        answer = self.client.request(
            method,
            path,
            json=body,
            headers={**self.headers, **{k.replace("_", "-"): v for k, v in headers.items()}},
        )
        self.status = answer.status_code
        self.answer = answer
        return answer.json()

    def sign_up(self, email: str = "owner@example.com") -> dict[str, Any]:
        data: dict[str, Any] = self(
            "POST",
            "/v1/auth/signup",
            {"name": "Chai", "email": email, "password": "a long password"},
        )
        self.headers = {"Authorization": f"Bearer {data.get('token')}"}
        return data

    def key(self, *scopes: str) -> str:
        return str(self("POST", "/v1/keys", {"name": "bot", "scopes": list(scopes)})["key"])


@pytest.fixture
def api(settings: Settings) -> Iterator[Api]:
    with TestClient(create_app(settings)) as client:
        made = Api(client)
        made.sign_up()
        yield made


Build = Callable[..., Api]
