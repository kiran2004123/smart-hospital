"""Alembic environment for Smart Hospital Platform database migrations."""
from __future__ import annotations

import os
from alembic import context
from sqlalchemy import engine_from_config, pool
from common.db import Base

target_metadata = Base.metadata


def run_migrations_online() -> None:
    cfg = context.config
    url = os.getenv("DATABASE_URL") or cfg.get_main_option("sqlalchemy.url")
    connectable = engine_from_config({"sqlalchemy.url": url}, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
