from typing import Dict, Any, List
import os
import time
from sqlalchemy import create_engine, inspect


DEMO_DB_ENV = os.getenv("READONLY_DEMO_DB_URL") or os.getenv("DEMO_DATABASE_URL")
DEMO_DB_URL = (
    DEMO_DB_ENV or "postgresql+psycopg2://postgres:postgres@localhost:5432/postgres"
)

# Mock schema fallback if MySQL database connection is offline during development/testing
FALLBACK_SCHEMA = {
    "categories": ["id INT PRIMARY KEY", "name VARCHAR(255)"],
    "products": ["id INT PRIMARY KEY", "name VARCHAR(255)", "category_id INT (FK -> categories.id)", "price DECIMAL(10,2)", "stock_quantity INT"],
    "customers": ["id INT PRIMARY KEY", "full_name VARCHAR(255)", "email VARCHAR(255)", "city VARCHAR(255)", "signup_date DATE"],
    "orders": ["id INT PRIMARY KEY", "customer_id INT (FK -> customers.id)", "order_date DATETIME", "status VARCHAR(50)"],
    "order_items": ["id INT PRIMARY KEY", "order_id INT (FK -> orders.id)", "product_id INT (FK -> products.id)", "quantity INT", "unit_price DECIMAL(10,2)"]
}


_SCHEMA_CACHE_TTL = 600.0
_schema_cache: Dict[str, List[str]] | None = None
_schema_cache_ts: float = 0.0


def _to_sync_psycopg2_url(url: str) -> str:
    base = url.split("?", 1)[0]
    for prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
        if base.startswith(prefix):
            return "postgresql+psycopg2://" + base[len(prefix):]
    return base


def introspect_schema() -> Dict[str, List[str]]:
    global _schema_cache, _schema_cache_ts
    now = time.monotonic()
    if _schema_cache is not None and (now - _schema_cache_ts) < _SCHEMA_CACHE_TTL:
        return _schema_cache

    engine = None
    try:
        sync_url = _to_sync_psycopg2_url(DEMO_DB_URL)
        engine = create_engine(
            sync_url,
            connect_args={"sslmode": "require", "connect_timeout": 10},
            pool_pre_ping=True,
        )
        inspector = inspect(engine)
        table_names = inspector.get_table_names(schema="demo")

        if not table_names:
            return FALLBACK_SCHEMA

        schema_info = {}
        for table in table_names:
            columns = inspector.get_columns(table, schema="demo")
            fks = inspector.get_foreign_keys(table, schema="demo")

            fk_map = {}
            for fk in fks:
                constrained_cols = fk.get("constrained_columns", [])
                referred_table = fk.get("referred_table", "")
                referred_cols = fk.get("referred_columns", [])
                for col in constrained_cols:
                    fk_map[col] = f"(FK -> {referred_table}.{','.join(referred_cols)})"

            col_defs = []
            for col in columns:
                c_name = col["name"]
                c_type = str(col["type"])
                fk_info = fk_map.get(c_name, "")
                col_defs.append(f"{c_name} {c_type} {fk_info}".strip())

            schema_info[table] = col_defs

        _schema_cache = schema_info
        _schema_cache_ts = time.monotonic()
        return schema_info
    except Exception as e:
        if DEMO_DB_ENV:
            print(f"SCHEMA INTROSPECTION ERROR: {repr(e)}")
            raise e
        return FALLBACK_SCHEMA
    finally:
        if engine is not None:
            engine.dispose()


def get_formatted_schema_context() -> str:
    schema = introspect_schema()
    lines = ["Target Database Schema:"]
    for table, cols in schema.items():
        lines.append(f"Table '{table}':")
        for col in cols:
            lines.append(f"  - {col}")
    return "\n".join(lines)
