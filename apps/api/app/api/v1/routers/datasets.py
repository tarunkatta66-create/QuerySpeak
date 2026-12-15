import asyncio
import json
import re
import time
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from groq import Groq
from pydantic import BaseModel
from sqlalchemy import text as sa_text

from app.api.v1.deps import get_current_user
from app.core.config import settings
from app.core.database import engine as admin_engine
from app.models.models import User
from app.services.ingest import (
    MAX_BYTES,
    MAX_TEXT_CHARS,
    TEXT_EXTRACT_PROMPT,
    IngestError,
    TableCandidate,
    build_preview,
    infer_schema,
    parse_llm_table,
    read_upload,
    sanitize_identifier,
    text_to_candidate,
    to_typed_frame,
)
from app.services.sandbox import ensure_sandbox, sandbox_engine, sync_sandbox_engine

router = APIRouter(tags=["Datasets"])

_TABLE_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_TRASH_NAME_RE = re.compile(r"^_trash_(\d+)_([a-z_][a-z0-9_]*)$")
_MAX_TABLES = 10
_MAX_TOTAL_ROWS = 200_000
_MAX_DB_BYTES = 350 * 1024 * 1024


class RestoreTrashRequest(BaseModel):
    trashed_name: str


def _parse_trash_name(trashed_name: str) -> Optional[tuple[int, str]]:
    m = _TRASH_NAME_RE.match(trashed_name)
    if not m:
        return None
    return int(m.group(1)), m.group(2)


async def _purge_expired_trash(conn, schema_name: str) -> None:
    try:
        res = await conn.execute(
            sa_text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = :s AND table_name LIKE '_trash_%'"
            ),
            {"s": schema_name},
        )
        now_ts = time.time()
        for (tname,) in res.fetchall():
            parsed = _parse_trash_name(tname)
            if parsed and (now_ts - parsed[0]) > 86400:
                await conn.execute(sa_text(f'DROP TABLE IF EXISTS "{schema_name}"."{tname}"'))
    except Exception:
        pass


async def _extract_candidates(
    file: Optional[UploadFile],
    text_input: Optional[str],
) -> list[TableCandidate]:
    if file is not None:
        buf = bytearray()
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > MAX_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"File exceeds maximum size of {MAX_BYTES // (1024 * 1024)} MB.",
                )
        return read_upload(file.filename or "upload", bytes(buf))

    if text_input is not None and text_input.strip():
        if len(text_input) > MAX_TEXT_CHARS * 4:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Text input exceeds maximum allowed size.",
            )
        snippet = text_input[:MAX_TEXT_CHARS]
        candidate = text_to_candidate(snippet, "pasted_data")
        if candidate is not None:
            return [candidate]

        def _extract_via_groq() -> str:
            client = Groq(api_key=settings.GROQ_API_KEY, timeout=25.0, max_retries=1)
            resp = client.chat.completions.create(
                model="openai/gpt-oss-120b",
                messages=[{"role": "user", "content": TEXT_EXTRACT_PROMPT + snippet}],
                temperature=0,
                max_tokens=2048,
            )
            return (resp.choices[0].message.content or "").strip()

        raw = await asyncio.to_thread(_extract_via_groq)
        return [parse_llm_table(raw)]

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Provide either a file or text to preview.",
    )


@router.post("/preview")
async def preview_dataset(
    file: Optional[UploadFile] = File(None),
    text_input: Optional[str] = Form(None, alias="text"),
    current_user: User = Depends(get_current_user),
):
    try:
        candidates = await _extract_candidates(file, text_input)
        return {"tables": [build_preview(c) for c in candidates]}
    except IngestError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post("/import")
async def import_dataset(
    file: Optional[UploadFile] = File(None),
    text_input: Optional[str] = Form(None, alias="text"),
    config: Optional[str] = Form(None),
    current_user: User = Depends(get_current_user),
):
    uid = current_user.id
    schema_name = f"u_{uid}"

    try:
        candidates = await _extract_candidates(file, text_input)
    except IngestError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Parse optional config
    selected_map: dict[str, str] = {}
    if config and config.strip():
        try:
            cfg = json.loads(config)
            for item in cfg.get("tables", []):
                src = str(item.get("source_name", "")).strip()
                tgt = str(item.get("table_name", "")).strip() or src
                if src:
                    selected_map[src] = tgt
        except Exception:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid config JSON.")

    chosen: list[tuple[TableCandidate, str]] = []
    if selected_map:
        for c in candidates:
            if c.name in selected_map:
                chosen.append((c, selected_map[c.name]))
    else:
        for c in candidates:
            chosen.append((c, c.name))

    if not chosen:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No tables selected for import.")

    # Check admin DB size limit
    async with admin_engine.connect() as conn:
        size_res = await conn.execute(sa_text("SELECT pg_database_size(current_database())"))
        db_size = int(size_res.scalar_one() or 0)
        if db_size > _MAX_DB_BYTES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Database storage limit reached. Cannot import more data.",
            )

        existing_res = await conn.execute(
            sa_text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = :s AND table_name NOT LIKE '_trash%'"
            ),
            {"s": schema_name},
        )
        existing_tables = [r[0] for r in existing_res.fetchall()]

        if len(existing_tables) + len(chosen) > _MAX_TABLES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Table limit exceeded (max {_MAX_TABLES} tables per user).",
            )

        existing_rows = 0
        for tbl in existing_tables:
            cnt_res = await conn.execute(sa_text(f'SELECT COUNT(*) FROM "{schema_name}"."{tbl}"'))
            existing_rows += int(cnt_res.scalar_one() or 0)

    # Prepare typed frames and check names & row limits
    prepared: list[tuple[str, object]] = []
    new_rows = 0
    existing_set = set(existing_tables)
    for cand, raw_name in chosen:
        tname = sanitize_identifier(raw_name, set(), "table")
        if tname in existing_set:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Table '{tname}' already exists. Rename it.",
            )
        existing_set.add(tname)
        schema = infer_schema(cand.df)
        typed = to_typed_frame(cand.df, schema)
        new_rows += len(typed)
        prepared.append((tname, typed))

    if existing_rows + new_rows > _MAX_TOTAL_ROWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Row limit exceeded (max {_MAX_TOTAL_ROWS} total rows per user).",
        )

    await ensure_sandbox(uid)

    def _write_sync():
        eng = sync_sandbox_engine(uid)
        try:
            for tname, typed in prepared:
                chunk = min(1000, 60000 // max(1, len(typed.columns)))
                typed.to_sql(
                    tname,
                    eng,
                    schema=schema_name,
                    index=False,
                    if_exists="fail",
                    method="multi",
                    chunksize=chunk,
                )
                with eng.begin() as c:
                    c.execute(sa_text(f'ALTER TABLE "{schema_name}"."{tname}" ADD COLUMN _qs_id BIGSERIAL UNIQUE'))
        finally:
            eng.dispose()

    await asyncio.to_thread(_write_sync)

    return {
        "imported": [
            {"table": tname, "rows": len(typed), "columns": len(typed.columns)}
            for tname, typed in prepared
        ]
    }


@router.get("/tables")
async def list_sandbox_tables(current_user: User = Depends(get_current_user)):
    uid = current_user.id
    schema_name = f"u_{uid}"

    # Check if sandbox schema exists without provisioning
    async with admin_engine.connect() as conn:
        sch_res = await conn.execute(
            sa_text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :s"),
            {"s": schema_name},
        )
        if sch_res.scalar_one_or_none() is None:
            return {"tables": []}

    eng = sandbox_engine(uid)
    try:
        async with eng.begin() as conn:
            await _purge_expired_trash(conn, schema_name)
            col_res = await conn.execute(
                sa_text(
                    "SELECT table_name, column_name, data_type "
                    "FROM information_schema.columns "
                    "WHERE table_schema = :s AND table_name NOT LIKE '_trash%' AND column_name <> '_qs_id' "
                    "ORDER BY table_name, ordinal_position"
                ),
                {"s": schema_name},
            )
            cols_by_table: dict[str, list[dict[str, str]]] = {}
            for tname, cname, dtype in col_res.fetchall():
                cols_by_table.setdefault(tname, []).append({"name": cname, "type": dtype})

            tables_out = []
            for tname, cols in cols_by_table.items():
                cnt_res = await conn.execute(sa_text(f'SELECT COUNT(*) FROM "{schema_name}"."{tname}"'))
                row_count = int(cnt_res.scalar_one() or 0)
                tables_out.append({"name": tname, "columns": cols, "rows": row_count})

            return {"tables": tables_out}
    finally:
        await eng.dispose()


@router.delete("/{table}")
async def delete_sandbox_table(table: str, current_user: User = Depends(get_current_user)):
    if not _TABLE_NAME_RE.match(table) or table.startswith("_trash"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid table name.")

    uid = current_user.id
    schema_name = f"u_{uid}"
    eng = sandbox_engine(uid)
    try:
        async with eng.begin() as conn:
            exists_res = await conn.execute(
                sa_text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_name = :t"
                ),
                {"s": schema_name, "t": table},
            )
            if exists_res.scalar_one_or_none() is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table not found.")

            trash_name = f"_trash_{int(time.time())}_{table}"
            await conn.execute(
                sa_text(f'ALTER TABLE "{schema_name}"."{table}" RENAME TO "{trash_name}"')
            )
        return {"deleted": table, "archived_as": trash_name}
    finally:
        await eng.dispose()


@router.get("/trash")
async def list_trash_tables(current_user: User = Depends(get_current_user)):
    uid = current_user.id
    schema_name = f"u_{uid}"

    async with admin_engine.connect() as conn:
        sch_res = await conn.execute(
            sa_text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :s"),
            {"s": schema_name},
        )
        if sch_res.scalar_one_or_none() is None:
            return {"tables": []}

    eng = sandbox_engine(uid)
    try:
        async with eng.begin() as conn:
            await _purge_expired_trash(conn, schema_name)
            res = await conn.execute(
                sa_text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_name LIKE '_trash_%' "
                    "ORDER BY table_name DESC"
                ),
                {"s": schema_name},
            )
            now_ts = time.time()
            items = []
            for (tname,) in res.fetchall():
                parsed = _parse_trash_name(tname)
                if not parsed:
                    continue
                ts, orig_name = parsed
                cnt_res = await conn.execute(sa_text(f'SELECT COUNT(*) FROM "{schema_name}"."{tname}"'))
                row_count = int(cnt_res.scalar_one() or 0)
                age_hours = round(max(0.0, (now_ts - ts) / 3600.0), 2)
                items.append({
                    "trashed_name": tname,
                    "original_name": orig_name,
                    "rows": row_count,
                    "age_hours": age_hours,
                })
            return {"tables": items}
    finally:
        await eng.dispose()


@router.post("/trash/restore")
async def restore_trash_table(
    request: RestoreTrashRequest,
    current_user: User = Depends(get_current_user),
):
    parsed = _parse_trash_name(request.trashed_name)
    if not parsed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid trashed table name.")
    _, orig_name = parsed

    uid = current_user.id
    schema_name = f"u_{uid}"
    eng = sandbox_engine(uid)
    try:
        async with eng.begin() as conn:
            trash_res = await conn.execute(
                sa_text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_name = :t"
                ),
                {"s": schema_name, "t": request.trashed_name},
            )
            if trash_res.scalar_one_or_none() is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trashed table not found.")

            orig_res = await conn.execute(
                sa_text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_name = :t"
                ),
                {"s": schema_name, "t": orig_name},
            )
            if orig_res.scalar_one_or_none() is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"A table named '{orig_name}' already exists. Rename or delete it first, then restore.",
                )

            await conn.execute(
                sa_text(f'ALTER TABLE "{schema_name}"."{request.trashed_name}" RENAME TO "{orig_name}"')
            )
        return {"restored": orig_name}
    finally:
        await eng.dispose()
