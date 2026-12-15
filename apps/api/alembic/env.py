import sys
import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# Add apps/api to path so imports work smoothly
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.models.base import Base
import app.models  # Import all models to ensure metadata registration

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

raw_db_url = os.environ.get("DATABASE_URL")
if not raw_db_url:
    raise RuntimeError("DATABASE_URL is not set")
sync_url = raw_db_url.split("?", 1)[0]
for _prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
    if sync_url.startswith(_prefix):
        sync_url = "postgresql+psycopg2://" + sync_url[len(_prefix):]
        break
config.set_main_option("sqlalchemy.url", sync_url.replace("%", "%%"))

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    configuration = config.get_section(config.config_ini_section, {})
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={"sslmode": "require"},
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
