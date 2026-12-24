"""Runs the migrations on the database of DATABASE_URL."""

from __future__ import annotations

from alembic import context

from invarpay.config import load
from invarpay.db import connect
from invarpay.models import Base

if context.is_offline_mode():
    context.configure(url=load().database_url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = connect(load().database_url)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=connection.dialect.name == "sqlite",
            # The sandbox keeps its own tables, and may live in the same database
            include_object=lambda _o, name, kind, _r, _c: (
                not (kind == "table" and str(name).startswith("gw_"))
            ),
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
