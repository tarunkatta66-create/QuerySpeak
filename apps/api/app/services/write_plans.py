import json
import logging
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy import text

from app.core.config import settings
from app.core.database import engine as admin_engine
from app.core.security import ALGORITHM, create_access_token
from app.services.sandbox import sandbox_engine
from app.services.sql_guard import GuardResult, add_returning_id, build_preimage, check_sql

logger = logging.getLogger(__name__)


def _safe_db_error(exc: Exception) -> str:
    msg = str(exc)
    if "DETAIL:" in msg:
        msg = msg.split("DETAIL:", 1)[0]
    msg = msg.strip().splitlines()[0] if msg.strip() else "Database error"
    return msg[:200]


async def plan_sandbox_write(user_id: int, guard: GuardResult) -> Dict[str, Any]:
    affected_rows: Optional[int] = None
    before_sample: List[Dict[str, Any]] = []

    if guard.kind in ("update", "delete") and not guard.has_join:
        pre = build_preimage(guard.sql)
        if pre is not None:
            rows_sql, count_sql = pre
            sb_eng = sandbox_engine(user_id)
            try:
                async with sb_eng.connect() as conn:
                    cnt_res = await conn.execute(text(count_sql))
                    affected_rows = int(cnt_res.scalar_one() or 0)
                    sample_res = await conn.execute(text(f"{rows_sql} LIMIT 5"))
                    for (r,) in sample_res.fetchall():
                        if isinstance(r, str):
                            before_sample.append(json.loads(r))
                        elif isinstance(r, dict):
                            before_sample.append(r)
            finally:
                await sb_eng.dispose()
    elif guard.kind == "insert":
        affected_rows = guard.insert_rows

    if affected_rows is not None and affected_rows > 10000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Too many rows (max 10,000). Narrow your condition.",
        )

    async with admin_engine.begin() as conn:
        rate_res = await conn.execute(
            text(
                "SELECT count(*) FROM public.audit_log "
                "WHERE user_id = :uid AND created_at > now() - interval '1 hour' "
                "AND status IN ('planned', 'executed')"
            ),
            {"uid": user_id},
        )
        recent_count = int(rate_res.scalar_one() or 0)
        if recent_count >= 30:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many write operations this hour. Please wait and try again.",
            )

        plan_id = uuid.uuid4()
        plan_token = create_access_token(
            data={
                "sub": str(user_id),
                "plan_id": str(plan_id),
                "sql": guard.sql,
                "kind": guard.kind,
                "table": guard.table,
            },
            expires_delta=timedelta(minutes=5),
        )

        await conn.execute(
            text(
                "INSERT INTO public.audit_log (user_id, plan_id, kind, table_name, sql, status) "
                "VALUES (:uid, :pid, :kind, :tbl, :sql, 'planned')"
            ),
            {
                "uid": user_id,
                "pid": str(plan_id),
                "kind": guard.kind,
                "tbl": guard.table,
                "sql": guard.sql,
            },
        )

    return {
        "type": "plan",
        "plan_token": plan_token,
        "kind": guard.kind,
        "table": guard.table,
        "summary": f"{guard.kind.upper()} on {guard.table}",
        "sql": guard.sql,
        "risk": guard.risk,
        "needs_typed_confirm": guard.needs_typed_confirm,
        "confirm_phrase": guard.confirm_phrase,
        "affected_rows": affected_rows,
        "before_sample": before_sample,
    }


async def confirm_sandbox_write(
    user_id: int, plan_token: str, confirm_text: Optional[str] = None
) -> Dict[str, Any]:
    try:
        claims = jwt.decode(plan_token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This plan has expired or is invalid. Please ask again.",
        )

    if str(claims.get("sub")) != str(user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    plan_id = claims.get("plan_id")
    sql = claims.get("sql", "")

    async with admin_engine.begin() as conn:
        upd = await conn.execute(
            text(
                "UPDATE public.audit_log SET status = 'executing' "
                "WHERE plan_id = :pid AND status = 'planned' RETURNING id"
            ),
            {"pid": plan_id},
        )
        row = upd.fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This plan was already used or has expired.",
            )
        audit_id = int(row[0])

    guard = check_sql(sql, mode="sandbox", own_schema=f"u_{user_id}")
    if not guard.ok or guard.sql != sql:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.audit_log SET status = 'planned' WHERE id = :id"),
                {"id": audit_id},
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This plan is no longer valid, please ask again.",
        )

    if guard.needs_typed_confirm and confirm_text != guard.confirm_phrase:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.audit_log SET status = 'planned' WHERE id = :id"),
                {"id": audit_id},
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Please type exactly: {guard.confirm_phrase}",
        )

    schema_name = f"u_{user_id}"
    sb_eng = sandbox_engine(user_id)
    rowcount = 0
    undo_payload: Any = None
    trash_name: Optional[str] = None

    try:
        async with sb_eng.begin() as sconn:
            if guard.kind in ("update", "delete") and not guard.has_join:
                pre = build_preimage(guard.sql)
                if pre is not None:
                    rows_sql, _ = pre
                    pre_res = await sconn.execute(text(rows_sql))
                    undo_payload = [
                        json.loads(r) if isinstance(r, str) else r
                        for (r,) in pre_res.fetchall()
                    ]
                exec_res = await sconn.execute(text(guard.sql))
                rowcount = exec_res.rowcount or 0
            elif guard.kind in ("update", "delete") and guard.has_join:
                exec_res = await sconn.execute(text(guard.sql))
                rowcount = exec_res.rowcount or 0
                undo_payload = None
            elif guard.kind == "insert":
                ins_sql = add_returning_id(guard.sql)
                exec_res = await sconn.execute(text(ins_sql))
                ids = [int(r[0]) for r in exec_res.fetchall()]
                rowcount = len(ids)
                undo_payload = ids
            elif guard.kind == "create_table":
                await sconn.execute(text(guard.sql))
                await sconn.execute(
                    text(f'ALTER TABLE "{schema_name}"."{guard.table}" ADD COLUMN _qs_id BIGSERIAL UNIQUE')
                )
                undo_payload = None
            elif guard.kind == "alter_table":
                await sconn.execute(text(guard.sql))
                undo_payload = None
            elif guard.kind == "drop_table":
                trash_name = f"_trash_{int(time.time())}_{guard.table}"
                await sconn.execute(
                    text(f'ALTER TABLE "{schema_name}"."{guard.table}" RENAME TO "{trash_name}"')
                )
                undo_payload = {"trash_name": trash_name}
    except Exception as exc:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.audit_log SET status = 'failed' WHERE id = :id"),
                {"id": audit_id},
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"The operation failed: {_safe_db_error(exc)}",
        )
    finally:
        await sb_eng.dispose()

    undo_id: Optional[int] = None
    async with admin_engine.begin() as conn:
        if undo_payload is not None:
            u_res = await conn.execute(
                text(
                    "INSERT INTO public.undo_log (user_id, audit_id, kind, table_name, payload) "
                    "VALUES (:uid, :aid, :kind, :tbl, CAST(:payload AS jsonb)) RETURNING id"
                ),
                {
                    "uid": user_id,
                    "aid": audit_id,
                    "kind": guard.kind,
                    "tbl": guard.table or "",
                    "payload": json.dumps(undo_payload),
                },
            )
            undo_id = int(u_res.scalar_one())

        await conn.execute(
            text("UPDATE public.audit_log SET status = 'executed', rowcount = :rc WHERE id = :id"),
            {"rc": rowcount, "id": audit_id},
        )

    return {"ok": True, "rowcount": rowcount, "undo_id": undo_id}


async def undo_sandbox_write(user_id: int, undo_id: int) -> Dict[str, Any]:
    async with admin_engine.begin() as conn:
        res = await conn.execute(
            text(
                "UPDATE public.undo_log SET undone_at = now() "
                "WHERE id = :id AND user_id = :uid AND undone_at IS NULL "
                "RETURNING id, audit_id, kind, table_name, payload"
            ),
            {"id": undo_id, "uid": user_id},
        )
        row = res.fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nothing to undo.")

        _, audit_id, kind, table_name, payload = row

    async def _release_claim() -> None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.undo_log SET undone_at = NULL WHERE id = :id AND user_id = :uid"),
                {"id": undo_id, "uid": user_id},
            )

    if payload is None:
        await _release_claim()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This action cannot be undone.")
    if isinstance(payload, str):
        payload = json.loads(payload)

    schema_name = f"u_{user_id}"
    sb_eng = sandbox_engine(user_id)
    try:
        async with sb_eng.begin() as sconn:
            if kind == "delete":
                await sconn.execute(
                    text(
                        f'INSERT INTO "{schema_name}"."{table_name}" '
                        f'SELECT * FROM jsonb_populate_recordset(null::"{schema_name}"."{table_name}", CAST(:p AS jsonb))'
                    ),
                    {"p": json.dumps(payload)},
                )
            elif kind == "update":
                col_res = await sconn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = :t AND column_name <> '_qs_id'"
                    ),
                    {"s": schema_name, "t": table_name},
                )
                cols = [r[0] for r in col_res.fetchall()]
                for item in payload:
                    if not cols:
                        continue
                    set_clause = ", ".join(f'"{c}" = :v_{i}' for i, c in enumerate(cols))
                    params = {f"v_{i}": item.get(c) for i, c in enumerate(cols)}
                    params["qsid"] = item.get("_qs_id")
                    await sconn.execute(
                        text(f'UPDATE "{schema_name}"."{table_name}" SET {set_clause} WHERE _qs_id = :qsid'),
                        params,
                    )
            elif kind == "insert":
                await sconn.execute(
                    text(f'DELETE FROM "{schema_name}"."{table_name}" WHERE _qs_id = ANY(:ids)'),
                    {"ids": payload},
                )
            elif kind == "drop_table":
                exists_res = await sconn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_schema = :s AND table_name = :t"
                    ),
                    {"s": schema_name, "t": table_name},
                )
                if exists_res.scalar_one_or_none() is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="A table with this name already exists; rename or delete it first.",
                    )
                trash_name = payload["trash_name"]
                await sconn.execute(
                    text(f'ALTER TABLE "{schema_name}"."{trash_name}" RENAME TO "{table_name}"')
                )
            else:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This action cannot be undone.")
    except HTTPException:
        await _release_claim()
        raise
    except Exception:
        logger.exception("Undo failed for undo_id=%s", undo_id)
        await _release_claim()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot undo: the table was changed or dropped after this action.",
        )
    finally:
        await sb_eng.dispose()

    if audit_id is not None:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.audit_log SET status = 'undone' WHERE id = :aid"),
                {"aid": audit_id},
            )

    return {"ok": True}


async def get_user_activity(user_id: int, limit: int = 30) -> List[Dict[str, Any]]:
    async with admin_engine.connect() as conn:
        res = await conn.execute(
            text(
                "SELECT a.id, a.plan_id, a.kind, a.table_name, a.sql, a.status, a.rowcount, a.created_at, "
                "u.id AS undo_id "
                "FROM public.audit_log a "
                "LEFT JOIN public.undo_log u ON u.audit_id = a.id AND u.undone_at IS NULL "
                "WHERE a.user_id = :uid "
                "ORDER BY a.created_at DESC "
                "LIMIT :lim"
            ),
            {"uid": user_id, "lim": limit},
        )
        items = []
        for r in res.fetchall():
            undo_id = r[8]
            items.append({
                "id": r[0],
                "plan_id": str(r[1]),
                "kind": r[2],
                "table_name": r[3],
                "sql": r[4],
                "status": r[5],
                "rowcount": r[6],
                "created_at": r[7].isoformat() if r[7] else None,
                "undoable": undo_id is not None,
                "undo_id": undo_id,
            })
        return items
