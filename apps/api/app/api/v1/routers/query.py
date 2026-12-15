import asyncio
import re
import ssl
import time
import os
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy import text

from app.db.session import get_db
from app.api.v1.deps import get_current_user
from app.models.models import User, QueryHistory
from app.schemas.query import QueryGenerateRequest, QueryGenerateResponse
from app.services.llm_service import generate_sql_with_explanation
from app.services.sandbox import ensure_sandbox, sandbox_engine
from app.services.sql_guard import check_sql
from app.services.write_plans import confirm_sandbox_write, plan_sandbox_write

# FIXED: Removed prefix="/query" to avoid double-prefixing (/api/v1/query/query/generate)
router = APIRouter(tags=["Query Engine"])

READONLY_DB_ENV = os.getenv("READONLY_DEMO_DB_URL") or os.getenv("DEMO_DATABASE_URL")


def _to_asyncpg_url(url: str) -> str:
    url = url.split("?", 1)[0]
    if url.startswith("postgresql+psycopg2://"):
        return url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


READONLY_DB_URL = _to_asyncpg_url(
    READONLY_DB_ENV or "postgresql+asyncpg://postgres:postgres@localhost:5432/queryspeak_demo_shop"
)

_ssl_ctx = ssl.create_default_context()
_ssl_ctx.check_hostname = False
_ssl_ctx.verify_mode = ssl.CERT_NONE

_readonly_engine = (
    create_async_engine(
        READONLY_DB_URL,
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args={"ssl": _ssl_ctx, "statement_cache_size": 0},
    )
    if READONLY_DB_ENV
    else None
)

# Mock table rows for demonstration if demo DB is not configured
MOCK_RESULT_DATA = {
    "columns": ["customer_name", "total_orders", "total_revenue"],
    "rows": [
        {"customer_name": "Acme Corp", "total_orders": 142, "total_revenue": 124500.0},
        {"customer_name": "Stark Industries", "total_orders": 98, "total_revenue": 98200.0},
        {"customer_name": "Wayne Enterprises", "total_orders": 87, "total_revenue": 85400.0},
        {"customer_name": "Cyberdyne Systems", "total_orders": 64, "total_revenue": 62100.0},
        {"customer_name": "Umbrella Corp", "total_orders": 51, "total_revenue": 45800.0},
    ]
}


class QueryExecuteRequest(BaseModel):
    sql: str


class ConfirmPlanRequest(BaseModel):
    plan_token: str
    confirm_text: Optional[str] = None


async def execute_sql_readonly(sql: str) -> tuple[List[str], List[Dict[str, Any]], int, bool]:
    start_time = time.time()
    if _readonly_engine is None:
        elapsed_ms = int((time.time() - start_time) * 1000)
        return MOCK_RESULT_DATA["columns"], MOCK_RESULT_DATA["rows"], elapsed_ms, False

    try:
        async with _readonly_engine.connect() as conn:
            result = await conn.execute(text(sql))
            columns = list(result.keys())
            fetched = result.fetchmany(1001)
            truncated = len(fetched) > 1000
            rows = [dict(zip(columns, row)) for row in fetched[:1000]]
            elapsed_ms = int((time.time() - start_time) * 1000)
            return columns, rows, elapsed_ms, truncated
    except Exception as e:
        print(f"DEMO DB EXECUTION ERROR: {repr(e)}")
        raise e


def _sanitize_sample(val: Any) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f\\\"]", " ", str(val))
    return re.sub(r"\s+", " ", cleaned).strip()[:60]


async def _get_sandbox_schema_context(user_id: int) -> str:
    schema_name = f"u_{user_id}"
    eng = sandbox_engine(user_id)
    try:
        async with eng.connect() as conn:
            res = await conn.execute(
                text(
                    "SELECT table_name, column_name, data_type "
                    "FROM information_schema.columns "
                    "WHERE table_schema = :s AND table_name NOT LIKE '_trash%' AND column_name <> '_qs_id' "
                    "ORDER BY table_name, ordinal_position"
                ),
                {"s": schema_name},
            )
            cols_by_table: Dict[str, List[str]] = {}
            for tname, cname, dtype in res.fetchall():
                cols_by_table.setdefault(tname, []).append(f"{cname} {dtype}")
        lines = ["Target Database Schema:"]
        sample_tables = len(cols_by_table) <= 15
        async with eng.connect() as conn:
            for tname, cols in cols_by_table.items():
                lines.append(f"Table '{tname}':")
                has_rows = False
                if sample_tables:
                    try:
                        r = await conn.execute(text(f'SELECT 1 FROM "{schema_name}"."{tname}" LIMIT 1'))
                        has_rows = r.scalar_one_or_none() is not None
                    except Exception:
                        has_rows = False

                for col in cols:
                    cname, dtype = col.split(" ", 1)
                    examples_str = ""
                    if has_rows and dtype.lower() in ("text", "character varying", "varchar", "character", "char"):
                        try:
                            s_res = await conn.execute(
                                text(f'SELECT DISTINCT "{cname}" FROM "{schema_name}"."{tname}" WHERE "{cname}" IS NOT NULL LIMIT 3')
                            )
                            vals = [
                                s for s in (_sanitize_sample(r[0]) for r in s_res.fetchall() if r[0] is not None) if s
                            ]
                            if vals:
                                examples_str = " — examples: " + ", ".join(f'"{v}"' for v in vals)
                        except Exception:
                            pass
                    lines.append(f"  - {cname} ({dtype}){examples_str}")
        return "\n".join(lines)
    finally:
        await eng.dispose()


async def execute_sql_sandbox(user_id: int, sql: str) -> tuple[List[str], List[Dict[str, Any]], int, bool]:
    start_time = time.time()
    eng = sandbox_engine(user_id)
    try:
        async with eng.connect() as conn:
            result = await conn.execute(text(sql))
            columns = list(result.keys())
            fetched = result.fetchmany(1001)
            truncated = len(fetched) > 1000
            rows = [dict(zip(columns, row)) for row in fetched[:1000]]
            elapsed_ms = int((time.time() - start_time) * 1000)
            return columns, rows, elapsed_ms, truncated
    finally:
        await eng.dispose()


@router.post("/generate")
async def generate_and_execute_query(
    request: QueryGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not request.prompt or not request.prompt.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Prompt query string cannot be empty.",
        )

    is_sandbox = request.source == "sandbox"
    mode = "sandbox" if is_sandbox else "demo"
    own_schema = f"u_{current_user.id}" if is_sandbox else None
    schema_override = None

    if is_sandbox:
        await ensure_sandbox(current_user.id)
        schema_override = await _get_sandbox_schema_context(current_user.id)

    # 1. Translate prompt to SQL via LLM service
    try:
        nl_query, generated_sql, explanation = await asyncio.to_thread(
            generate_sql_with_explanation,
            request.prompt,
            schema_context_override=schema_override,
            source=request.source,
            mode=mode,
            own_schema=own_schema,
        )
    except ValueError as err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(err),
        )

    # 2. Enforce SQL guard
    guard = check_sql(generated_sql, mode=mode, own_schema=own_schema)
    if not guard.ok:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"type": "error", "message": guard.reason})
    if is_sandbox and guard.kind != "read":
        return await plan_sandbox_write(current_user.id, guard)

    # 3. Execute ONLY guard.sql against target database (with 1 retry on execution error)
    try:
        if is_sandbox:
            columns, rows, execution_time_ms, truncated = await execute_sql_sandbox(current_user.id, guard.sql)
        else:
            columns, rows, execution_time_ms, truncated = await execute_sql_readonly(guard.sql)
    except Exception as exec_err:
        try:
            nl_query, retry_sql, explanation = await asyncio.to_thread(
                generate_sql_with_explanation,
                request.prompt,
                error_context=str(exec_err),
                schema_context_override=schema_override,
                source=request.source,
                mode=mode,
                own_schema=own_schema,
            )
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))

        guard = check_sql(retry_sql, mode=mode, own_schema=own_schema)
        if not guard.ok:
            return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"type": "error", "message": guard.reason})
        if is_sandbox and guard.kind != "read":
            return await plan_sandbox_write(current_user.id, guard)
        if is_sandbox:
            columns, rows, execution_time_ms, truncated = await execute_sql_sandbox(current_user.id, guard.sql)
        else:
            columns, rows, execution_time_ms, truncated = await execute_sql_readonly(guard.sql)

    # 4. Save execution record to QueryHistory app metadata DB
    try:
        history_entry = QueryHistory(
            user_id=current_user.id,
            connection_id=None,
            natural_language_query=nl_query,
            generated_sql=guard.sql,
            was_successful=True,
            execution_time_ms=execution_time_ms,
        )
        db.add(history_entry)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        print(f"Warning: Failed to save query history: {exc}")

    return {
        "type": "result",
        "natural_language_query": nl_query,
        "generated_sql": guard.sql,
        "columns": columns,
        "rows": rows,
        "execution_time_ms": execution_time_ms,
        "was_successful": True,
        "truncated": truncated,
        "explanation": explanation,
    }


@router.post("/confirm")
async def confirm_write_plan(
    request: ConfirmPlanRequest,
    current_user: User = Depends(get_current_user),
):
    return await confirm_sandbox_write(
        current_user.id, request.plan_token, request.confirm_text
    )


@router.post("/execute-sql", response_model=QueryGenerateResponse)
async def execute_sql_query(
    request: QueryExecuteRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not request.sql or not request.sql.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="SQL query string cannot be empty.",
        )

    # 1. Enforce SQL guard
    guard = check_sql(request.sql, mode="demo", own_schema=None)
    if not guard.ok:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": guard.reason})

    # 2. Execute ONLY guard.sql against read-only demo database
    columns, rows, execution_time_ms, truncated = await execute_sql_readonly(guard.sql)

    # 3. Save execution record to QueryHistory app metadata DB
    nl_query = "(edited SQL — no natural language)"
    try:
        history_entry = QueryHistory(
            user_id=current_user.id,
            connection_id=None,
            natural_language_query=nl_query,
            generated_sql=guard.sql,
            was_successful=True,
            execution_time_ms=execution_time_ms,
        )
        db.add(history_entry)
        await db.commit()
    except Exception as exc:
        await db.rollback()
        print(f"Warning: Failed to save query history: {exc}")

    return QueryGenerateResponse(
        natural_language_query=nl_query,
        generated_sql=guard.sql,
        columns=columns,
        rows=rows,
        execution_time_ms=execution_time_ms,
        was_successful=True,
        truncated=truncated,
    )
