"""Puts the parts together for a server: one database, many merchants, each with a gateway."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

import bcrypt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import inspect, select, text

from invarpay import audit
from invarpay.clock import new_id, now
from invarpay.config import Settings
from invarpay.db import Database
from invarpay.desk import Desk
from invarpay.errors import Conflict, InvarPayError, NotFound
from invarpay.gateways import Gateway
from invarpay.gateways.razorpay import Razorpay
from invarpay.gateways.sandbox import WEBHOOK_SECRET, Sandbox
from invarpay.models import SCHEMA, ApiKey, Base, Connection, Merchant, User

SCOPES = {
    "read": "See orders, payments, books and reports",
    "orders": "Create orders and start payments",
    "propose": "Propose refunds and retries, which a person has to approve",
    "settlements": "Import settlement reports and bank credits",
    "shop": "Fill carts and ask buyers for confirmation",
    "agent": "Marks the key as one of an AI: it may only propose refunds that are owed",
}
ROLES = {
    "viewer": {"read"},
    "member": {"read", "orders", "propose", "settlements", "shop", "approve", "phone", "sandbox"},
    "owner": {
        "read", "orders", "propose", "settlements", "shop", "approve", "phone", "sandbox", "admin",
    },
}  # fmt: skip


class Office:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings.database_url)
        same = settings.sandbox_url == settings.database_url
        self._gateway_db = self.db if same else Database(settings.sandbox_url)
        self._sandboxes: dict[str, Sandbox] = {}

    def create_tables(self) -> None:
        """Make the tables in an empty database. One of another version is left alone."""
        with self.db.tx() as session:
            connection = session.connection()
            found = None
            if inspect(connection).has_table("alembic_version"):
                found = session.scalar(text("SELECT version_num FROM alembic_version"))
            if found and found != SCHEMA:
                raise InvarPayError(
                    f"The database has version {found}, and this program needs {SCHEMA}. "
                    "Run: alembic upgrade head"
                )
            if not found:
                Base.metadata.create_all(connection)
                session.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS alembic_version "
                        "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                    )
                )
                session.execute(
                    text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": SCHEMA}
                )

    def close(self) -> None:
        self.db.close()
        self._gateway_db.close()

    # Secrets

    def _key(self, purpose: str) -> bytes:
        """A different key for every purpose, all from the one secret."""
        return HKDF(SHA256(), 32, None, purpose.encode()).derive(self.settings.secret_key.encode())

    def key_text(self, purpose: str) -> str:
        return self._key(purpose).hex()

    def _box(self) -> Fernet:
        return Fernet(base64.urlsafe_b64encode(self._key("connections")))

    # Merchants and people

    def add_merchant(self, name: str, email: str, password: str, *, role: str = "owner") -> User:
        if len(password) < 10:
            raise InvarPayError("The password needs at least 10 characters")
        if len(password.encode()) > 72:
            raise InvarPayError("The password may have at most 72 bytes")
        email = email.strip().lower()
        if "@" not in email or len(email) > 254:
            raise InvarPayError("This is not an email address")
        if not name.strip():
            raise InvarPayError("The name is missing")
        hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        with self.db.tx() as session:
            if session.scalar(select(User.id).where(User.email == email)):
                raise Conflict("This email address is taken")
            merchant = Merchant(id=new_id("mer"), name=name.strip()[:120])
            session.add(merchant)
            session.flush()
            user = User(
                id=new_id("usr"),
                merchant_id=merchant.id,
                email=email,
                password_hash=hashed,
                role=role,
            )
            session.add(user)
            session.add(Connection(id=new_id("con"), merchant_id=merchant.id, provider="sandbox"))
            session.flush()
            audit.record(session, merchant.id, f"person:{email}", "merchant.created", name=name)
            return user

    def login(self, email: str, password: str) -> User | None:
        with self.db.read() as session:
            user = session.scalar(select(User).where(User.email == email.strip().lower()))
        # Take the same time for an unknown address, so that nobody can find out who is a customer
        known = user.password_hash if user else _NOBODY
        fits = bcrypt.checkpw(password.encode()[:72], known.encode())
        return user if user and fits else None

    # API keys

    def add_key(
        self, merchant_id: str, name: str, scopes: list[str], actor: str
    ) -> tuple[str, ApiKey]:
        """Returns the key, which is shown once. Only its hash is kept."""
        unknown = [s for s in scopes if s not in SCOPES]
        if unknown or not scopes:
            raise InvarPayError(f"Choose from these permissions: {', '.join(SCOPES)}")
        secret = secrets.token_hex(24)
        with self.db.tx() as session:
            key = ApiKey(
                id=new_id("key"),
                merchant_id=merchant_id,
                name=name.strip()[:80] or "key",
                secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
                scopes=sorted(set(scopes)),
            )
            session.add(key)
            session.flush()
            audit.record(
                session,
                merchant_id,
                actor,
                "key.created",
                key=key.id,
                name=key.name,
                scopes=key.scopes,
            )
            return f"ip_{key.id.removeprefix('key_')}_{secret}", key

    def find_key(self, given: str) -> ApiKey | None:
        """One lookup by id, and one comparison. The secret has 192 bits, so a fast hash is fine."""
        parts = given.split("_")
        if len(parts) != 3 or parts[0] != "ip":
            return None
        with self.db.read() as session:
            key = session.get(ApiKey, f"key_{parts[1]}")
        hashed = hashlib.sha256(parts[2].encode()).hexdigest()
        if key is None or key.revoked_at or not hmac.compare_digest(hashed, key.secret_hash):
            return None
        if not key.last_used_at or (now() - key.last_used_at).total_seconds() > 60:
            with self.db.tx() as session:
                session.get_one(ApiKey, key.id).last_used_at = now()
        return key

    def revoke_key(self, merchant_id: str, key_id: str, actor: str) -> None:
        with self.db.tx() as session:
            key = session.get(ApiKey, key_id)
            if key is None or key.merchant_id != merchant_id:
                raise NotFound("There is no such key")
            if not key.revoked_at:
                key.revoked_at = now()
                audit.record(session, merchant_id, actor, "key.revoked", key=key.id)

    # Gateways

    def connect_razorpay(
        self, merchant_id: str, key_id: str, key_secret: str, webhook_secret: str, actor: str
    ) -> Connection:
        Razorpay(key_id, key_secret)  # refuses a live key
        if len(webhook_secret) < 12:
            raise InvarPayError("The webhook secret needs at least 12 characters")
        with self.db.tx() as session:
            connection = self._connection(session.scalar, merchant_id)
            box = self._box()
            connection.provider, connection.key_id = "razorpay", key_id
            connection.key_secret = box.encrypt(key_secret.encode())
            connection.webhook_secret = box.encrypt(webhook_secret.encode())
            session.add(connection)
            audit.record(
                session, merchant_id, actor, "gateway.connected", provider="razorpay", key_id=key_id
            )
            return connection

    @staticmethod
    def _connection(scalar, merchant_id: str) -> Connection:  # type: ignore[no-untyped-def]
        connection: Connection | None = scalar(
            select(Connection).where(Connection.merchant_id == merchant_id)
        )
        if connection is None:
            raise NotFound("There is no such merchant")
        return connection

    def connection(self, merchant_id: str) -> Connection:
        with self.db.read() as session:
            return self._connection(session.scalar, merchant_id)

    def webhook_secret(self, connection: Connection) -> str:
        if connection.provider == "sandbox":
            return WEBHOOK_SECRET
        return self._box().decrypt(connection.webhook_secret or b"").decode()

    def sandbox(self, merchant_id: str) -> Sandbox:
        if merchant_id not in self._sandboxes:
            self._sandboxes[merchant_id] = Sandbox(self._gateway_db, merchant_id)
        return self._sandboxes[merchant_id]

    def desk(self, merchant_id: str) -> Desk:
        connection = self.connection(merchant_id)
        gateway: Gateway
        if connection.provider == "razorpay":
            secret = self._box().decrypt(connection.key_secret or b"").decode()
            gateway = Razorpay(connection.key_id, secret)
        else:
            gateway = self.sandbox(merchant_id)
        return Desk(self.db, gateway, merchant_id)

    def pump(self, merchant_id: str) -> int:
        """Bring the webhooks of the sandbox to the desk, as the internet would."""
        sandbox = self.sandbox(merchant_id)
        desk = Desk(self.db, sandbox, merchant_id)
        waiting = sandbox.webhooks()
        if sandbox.trouble.webhooks_lost:
            return 0
        for webhook in waiting:
            desk.webhook(webhook.body, webhook.signature, webhook.event_id, WEBHOOK_SECRET)
        return len(waiting)

    def sweep(self) -> dict[str, int]:
        """One round of the worker, for every merchant."""
        done: dict[str, int] = {}
        with self.db.read() as session:
            merchants = session.scalars(select(Merchant.id)).all()
        for merchant_id in merchants:
            for name, count in self.desk(merchant_id).sweep().items():
                done[name] = done.get(name, 0) + count
        return done


# The hash of a password that nobody has
_NOBODY = bcrypt.hashpw(secrets.token_bytes(16).hex().encode(), bcrypt.gensalt()).decode()
