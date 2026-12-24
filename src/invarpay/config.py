"""Settings, read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from invarpay.errors import InvarPayError

_WEAK = {"", "change-me", "changeme", "secret", "password"}


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> list[str]:
    return [part.strip() for part in os.environ.get(name, "").split(",") if part.strip()]


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///invarpay.db"
    gateway_url: str = ""  # where the sandbox gateway keeps its own books
    secret_key: str = field(default="", repr=False)
    demo: bool = False
    cors_origins: tuple[str, ...] = ()
    allow_signup: bool = False
    requests_per_minute: int = 240
    trust_proxy: bool = False
    console_dir: str = ""  # the built web console, to serve it from the same address
    session_minutes: int = 720
    # The model of the investigator. Without one, the built-in rules do the work.
    ai_provider: str = ""  # openai, anthropic or google
    ai_model: str = ""
    ai_key: str = field(default="", repr=False)
    ai_base_url: str = ""

    def check(self) -> None:
        """Refuse to serve with a guessable secret."""
        if self.secret_key.lower() in _WEAK or len(self.secret_key) < 32:
            raise InvarPayError(
                "SECRET_KEY is missing or too short. Create one with: "
                'python -c "import secrets; print(secrets.token_hex(32))"'
            )

    @property
    def sandbox_url(self) -> str:
        """SQLite allows one writer, so the sandbox gateway gets a file of its own there."""
        if self.gateway_url:
            return self.gateway_url
        if self.database_url.startswith("sqlite:///") and ":memory:" not in self.database_url:
            path = self.database_url.removesuffix(".db")
            return f"{path}-gateway.db"
        return self.database_url


def database_url(url: str) -> str:
    """Accept the spellings that hosting services use."""
    for old in ("postgresql+asyncpg://", "postgresql+psycopg2://", "postgres://", "postgresql://"):
        if url.startswith(old):
            return "postgresql+psycopg://" + url.removeprefix(old)
    if url.startswith("sqlite+aiosqlite://"):
        return "sqlite://" + url.removeprefix("sqlite+aiosqlite://")
    return url


def load() -> Settings:
    env = os.environ.get
    provider = env("AI_PROVIDER", "").strip().lower()
    if provider not in {"", "openai", "anthropic", "google"}:
        raise InvarPayError("AI_PROVIDER must be openai, anthropic or google")
    return Settings(
        database_url=database_url(env("DATABASE_URL") or "sqlite:///invarpay.db"),
        gateway_url=database_url(env("GATEWAY_DATABASE_URL", "")),
        secret_key=env("SECRET_KEY", ""),
        demo=_flag("DEMO"),
        cors_origins=tuple(_list("CORS_ORIGINS")),
        allow_signup=_flag("ALLOW_SIGNUP"),
        requests_per_minute=int(env("REQUESTS_PER_MINUTE") or 240),
        trust_proxy=_flag("TRUST_PROXY"),
        console_dir=env("CONSOLE_DIR", ""),
        session_minutes=int(env("SESSION_MINUTES") or 720),
        ai_provider=provider,
        ai_model=env("AI_MODEL", ""),
        ai_key=env("AI_API_KEY", ""),
        ai_base_url=env("AI_BASE_URL", "").rstrip("/"),
    )
