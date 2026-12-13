import ssl
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncEngine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.database import engine as admin_engine
from app.services.sandbox_admin import derive_password, provision_statements

_provisioned_users: set[int] = set()

_ssl_ctx = ssl.create_default_context()
_ssl_ctx.check_hostname = False
_ssl_ctx.verify_mode = ssl.CERT_NONE


def _sandbox_user(user_id: int) -> str:
    if settings.SANDBOX_PROJECT_REF:
        return f"u_{user_id}.{settings.SANDBOX_PROJECT_REF}"
    return f"u_{user_id}"


async def ensure_sandbox(user_id: int) -> None:
    if user_id in _provisioned_users:
        return

    pw = derive_password(user_id, settings.SECRET_KEY)
    async with admin_engine.connect() as conn:
        res = await conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :n"),
            {"n": f"u_{user_id}"},
        )
        role_exists = res.scalar_one_or_none() is not None

    stmts = provision_statements(user_id, pw, role_exists)
    async with admin_engine.connect() as conn:
        ac_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        for stmt in stmts:
            await ac_conn.execute(text(stmt))

    _provisioned_users.add(user_id)


def sandbox_engine(user_id: int) -> AsyncEngine:
    pw = derive_password(user_id, settings.SECRET_KEY)
    user = _sandbox_user(user_id)
    url = (
        f"postgresql+asyncpg://{user}:{pw}"
        f"@{settings.SANDBOX_DB_HOST}:{settings.SANDBOX_DB_PORT}/{settings.SANDBOX_DB_NAME}"
    )
    return create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"ssl": _ssl_ctx, "statement_cache_size": 0},
    )


def sync_sandbox_engine(user_id: int):
    pw = derive_password(user_id, settings.SECRET_KEY)
    user = _sandbox_user(user_id)
    url = (
        f"postgresql+psycopg2://{user}:{pw}"
        f"@{settings.SANDBOX_DB_HOST}:{settings.SANDBOX_DB_PORT}/{settings.SANDBOX_DB_NAME}"
    )
    return create_engine(
        url,
        poolclass=NullPool,
        connect_args={"sslmode": "require"},
    )
