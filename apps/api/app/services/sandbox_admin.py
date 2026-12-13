"""Per-user sandbox provisioning for QuerySpeak. Pure statement builders (no DB access).

Every user gets: a LOGIN role u_<id> (no memberships, no inheritance) and a schema u_<id> that the role
can use and create tables in. The app connects AS that role for anything that comes from the LLM, so
Postgres itself enforces tenant isolation even if the SQL guard had a bug.
"""
from __future__ import annotations

import hashlib
import hmac


def sandbox_names(user_id: int) -> tuple[str, str]:
    uid = int(user_id)
    if uid <= 0:
        raise ValueError("bad user id")
    return f"u_{uid}", f"u_{uid}"          # (role, schema)


def derive_password(user_id: int, secret: str) -> str:
    """Deterministic per-user DB password, hex only (safe to put in a SQL literal)."""
    return hmac.new(secret.encode(), f"sandbox:{int(user_id)}".encode(), hashlib.sha256).hexdigest()[:40]


def provision_statements(user_id: int, password_hex: str, role_exists: bool) -> list[str]:
    role, schema = sandbox_names(user_id)
    if not password_hex.isalnum():
        raise ValueError("password must be alphanumeric")
    first = (f"ALTER ROLE {role} WITH LOGIN PASSWORD '{password_hex}'" if role_exists
             else f"CREATE ROLE {role} LOGIN NOINHERIT CONNECTION LIMIT 3 PASSWORD '{password_hex}'")
    return [
        first,
        f"ALTER ROLE {role} SET search_path = {schema}",
        f"ALTER ROLE {role} SET statement_timeout = '8s'",
        f"ALTER ROLE {role} SET lock_timeout = '3s'",
        f"ALTER ROLE {role} SET idle_in_transaction_session_timeout = '15s'",
        f"CREATE SCHEMA IF NOT EXISTS {schema}",
        f"GRANT USAGE, CREATE ON SCHEMA {schema} TO {role}",
    ]
