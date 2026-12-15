# Bug Report

## 1. Command results
- **a) `cd apps/api && pytest -q`** (with `DATABASE_URL`, `SECRET_KEY`, `GROQ_API_KEY` set):
  `9 failed, 244 passed, 7 warnings in 62.78s`
  Failures: 3 in `tests/test_auth.py` (outdated expected error strings / `refresh_token`), 2 in `tests/test_db_ssl.py` (`execute_sql_readonly` is now `async def`), 3 in `tests/test_llm_service.py` and 1 in `tests/test_query.py` (still mocking `google.generativeai` instead of `groq`).
- **b) `cd apps/web && npm run build`**:
  Exited 0 (`✓ 464 modules transformed`, `dist/assets/index-BSMd1RFW.js 531.53 kB`, `✓ built in 11.63s`). Note: Vite warns about chunk > 500 kB.
- **c) `cd apps/api && python -c "from app.main import app; print(len(app.routes))"`**:
  Exited 0, output: `21`.
- **d) `cd apps/web && npx tsc --noEmit`**:
  Exited 0, 0 errors, no output.

## 2. Findings

### [ID: F-001] [Severity: HIGH] Alembic InterpolationMissingOptionError on %(DATABASE_URL)s
- Area: F
- File: apps/api/alembic.ini:89, apps/api/alembic/env.py:44
- Evidence:
```ini
sqlalchemy.url = %(DATABASE_URL)s
```
```
configparser.InterpolationMissingOptionError: Bad value substitution: option 'sqlalchemy.url' in section 'alembic' contains an interpolation key 'database_url' which is not a valid option name. Raw value: '%(DATABASE_URL)s'
```
- Impact: Running any `alembic` command (`alembic current`, `alembic upgrade head`) crashes before migrations can execute because `config.get_section()` evaluates `%(DATABASE_URL)s` via `configparser` interpolation.
- Suggested fix: Set `sqlalchemy.url =` (empty) in `alembic.ini` so `configparser` does not attempt interpolation before `env.py` injects `os.environ["DATABASE_URL"]`.

### [ID: F-002] [Severity: HIGH] Entire uploaded file is read into memory before MAX_BYTES check
- Area: C
- File: apps/api/app/api/v1/routers/datasets.py:40-46
- Evidence:
```python
    if file is not None:
        data = await file.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
```
- Impact: An authenticated user can upload a large file (e.g., hundreds of MB) and exhaust the 512 MB Railway container RAM before the 4 MB size check rejects it.
- Suggested fix: Stream chunks with `await file.read(1024 * 1024)` in a loop and abort immediately with HTTP 413 once total bytes exceed `MAX_BYTES`.

### [ID: F-003] [Severity: HIGH] Synchronous Groq API calls without timeout block the FastAPI event loop
- Area: E
- File: apps/api/app/services/llm_service.py:41-46, apps/api/app/api/v1/routers/datasets.py:55-60
- Evidence:
```python
def _call_groq(client: Groq, messages: list[dict[str, str]], model: str = "llama-3.3-70b-versatile") -> str:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
```
- Impact: Calling synchronous `Groq(...).chat.completions.create(...)` without a request timeout inside `async def` routes blocks the entire asyncio event loop for all concurrent users until Groq responds or times out.
- Suggested fix: Pass a bounded `timeout` (e.g., `timeout=20.0`) to `Groq(...)` and run the synchronous call via `await asyncio.to_thread(...)` or use `AsyncGroq`.

### [ID: F-004] [Severity: MEDIUM] Concurrent undo requests can double-execute due to non-atomic check
- Area: B
- File: apps/api/app/services/write_plans.py:259-271
- Evidence:
```python
    async with admin_engine.begin() as conn:
        res = await conn.execute(
            text(
                "SELECT id, audit_id, kind, table_name, payload "
                "FROM public.undo_log "
                "WHERE id = :id AND user_id = :uid AND undone_at IS NULL"
            ),
```
- Impact: Two concurrent `POST /api/v1/undo/{undo_id}` requests can both read `undone_at IS NULL` before either sets `undone_at = now()`, causing duplicate row inserts or conflicting table renames.
- Suggested fix: Claim the undo row atomically first using `UPDATE public.undo_log SET undone_at = now() WHERE id = :id AND user_id = :uid AND undone_at IS NULL RETURNING ...` (or `SELECT ... FOR UPDATE`), rolling back if the sandbox undo fails.

### [ID: F-005] [Severity: MEDIUM] Undo fails with unhandled 500 if target table was altered or dropped
- Area: B
- File: apps/api/app/services/write_plans.py:279-305
- Evidence:
```python
            if kind == "delete":
                await sconn.execute(
                    text(
                        f'INSERT INTO "{schema_name}"."{table_name}" '
                        f'SELECT * FROM jsonb_populate_recordset(null::"{schema_name}"."{table_name}", CAST(:p AS jsonb))'
                    ),
```
- Impact: If the user altered or dropped the table after an `INSERT`, `UPDATE`, or `DELETE`, `POST /undo/{undo_id}` raises an uncaught database exception and returns a 500 Internal Server Error.
- Suggested fix: Wrap the sandbox undo execution in `try/except` and return a clean HTTP 400 or 409 error explaining that the table schema has changed.

### [ID: F-006] [Severity: MEDIUM] Health endpoints return raw exception strings to clients
- Area: D
- File: apps/api/app/api/v1/routers/health.py:14-15, 24-25
- Evidence:
```python
    except Exception as e:
        return {"status": "unhealthy", "database": str(e)}
...
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))
```
- Impact: Unauthenticated callers to `/health/` or `/health/db` receive raw database/driver exception text (`str(e)`), which can leak internal hostnames, ports, or schema details.
- Suggested fix: Log the exception server-side and return a generic `"unhealthy"` / `"Database unavailable"` message to the client.

### [ID: F-007] [Severity: MEDIUM] Prompt injection via unsanitized newlines in sandbox sample values
- Area: E
- File: apps/api/app/api/v1/routers/query.py:127
- Evidence:
```python
vals = [str(r[0])[:60].replace('"', "'") for r in s_res.fetchall() if r[0] is not None]
if vals:
    examples_str = " — examples: " + ", ".join(f'"{v}"' for v in vals)
```
- Impact: Imported text cells containing `\n` or `\r` are interpolated directly into the LLM system prompt, allowing crafted cell content to inject new prompt lines/instructions.
- Suggested fix: Strip/replace `\r`, `\n`, and control characters in sample values before formatting them into the schema context string.

### [ID: F-008] [Severity: MEDIUM] Synchronous schema introspection blocks event loop in async route
- Area: E
- File: apps/api/app/services/schema_service.py:29-39
- Evidence:
```python
def introspect_schema() -> Dict[str, List[str]]:
    engine = None
    try:
        sync_url = _to_sync_psycopg2_url(DEMO_DB_URL)
        engine = create_engine(
            sync_url,
            connect_args={"sslmode": "require", "connect_timeout": 10},
```
- Impact: On a demo query cache miss, `generate_and_execute_query` (`async def`) synchronously connects to Postgres via `psycopg2`, blocking the event loop for up to 10 seconds.
- Suggested fix: Cache the demo schema context at startup or execute `generate_sql_with_explanation` inside `await asyncio.to_thread(...)`.

### [ID: F-009] [Severity: MEDIUM] Missing ORM models and indexes on audit_log and undo_log
- Area: F
- File: apps/api/alembic/versions/003_audit_and_undo_logs.py:18-39
- Evidence:
```sql
        CREATE TABLE public.audit_log (
            id serial primary key,
            user_id integer not null,
            plan_id uuid not null unique,
```
- Impact: `audit_log` and `undo_log` have no SQLAlchemy models in `models.py` and lack composite indexes on `(user_id, created_at)` and `(user_id, undone_at)`, causing sequential scans on rate-limit and activity queries as the tables grow.
- Suggested fix: Add a migration creating indexes on `audit_log(user_id, created_at DESC)` and `undo_log(user_id, undone_at)`.

### [ID: F-010] [Severity: MEDIUM] CSV export does not neutralize spreadsheet formula prefixes
- Area: G
- File: apps/web/src/components/ResultsPanel.tsx:66-68
- Evidence:
```tsx
    const rowLines = data.rows.map((row) =>
      data.columns.map((col) => `"${String(row[col] ?? '').replace(/"/g, '""')}"`).join(',')
    );
```
- Impact: If a queried cell begins with `=`, `+`, `-`, or `@`, opening the exported CSV in Excel or Google Sheets can execute arbitrary spreadsheet formulas (CSV injection).
- Suggested fix: Prefix any cell value whose string representation starts with `=`, `+`, `-`, or `@` with a leading single quote (`'`) before quoting.

### [ID: F-011] [Severity: MEDIUM] Out-of-order query responses can overwrite newer results in App.tsx
- Area: G
- File: apps/web/src/App.tsx:88-100
- Evidence:
```tsx
  const handleRunPrompt = async (promptText: string) => {
    const promptToRun = promptText.trim();
    if (!promptToRun || orbStatus === 'thinking') return;
    ...
    const response = await generateQuery(promptToRun, source);
```
- Impact: Although the Run button is disabled while `orbStatus === 'thinking'`, switching `source` resets `orbStatus` to `'idle'` without cancelling an in-flight `generateQuery` request, allowing a slower Demo response to overwrite My Workspace state (or vice versa).
- Suggested fix: Track a monotonic request ID ref (or `AbortController`) and ignore responses whose request ID does not match the latest request or current `source`.

### [ID: F-012] [Severity: MEDIUM] No rate limiting on auth register/login endpoints
- Area: D
- File: apps/api/app/api/v1/routers/auth.py:11-17
- Evidence:
```python
@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(user_in: UserCreate, db: AsyncSession = Depends(get_db)):
    return await auth_service.register_user(db, user_in)

@router.post("/login", response_model=Token)
async def login(user_in: UserLogin, db: AsyncSession = Depends(get_db)):
```
- Impact: Attackers can brute-force user passwords or spam account creation without throttling.
- Suggested fix: Add per-IP rate limiting (e.g., via `slowapi` or an in-memory/DB sliding window) on `/auth/login` and `/auth/register`.

### [ID: F-013] [Severity: MEDIUM] railway.toml runs pip install inside startCommand on every boot
- Area: H
- File: railway.toml:5
- Evidence:
```toml
[deploy]
startCommand = "cd apps/api && pip install -r requirements.txt && uvicorn app.main:app --host 0.0.0.0 --port $PORT"
```
- Impact: Every container restart re-installs all Python packages before Uvicorn binds `$PORT`, slowing cold starts and risking exceeding the 60s `healthcheckTimeout`.
- Suggested fix: Move `pip install -r apps/api/requirements.txt` to `[build]` (`buildCommand`) so `startCommand` only runs `uvicorn`.

### [ID: F-014] [Severity: LOW] Outdated test suite causes 9 pytest failures
- Area: H
- File: apps/api/tests/test_auth.py:47, apps/api/tests/test_db_ssl.py:11, apps/api/tests/test_llm_service.py:11, apps/api/tests/test_query.py:84
- Evidence:
```
FAILED tests/test_auth.py::test_duplicate_email_registration_fails
FAILED tests/test_db_ssl.py::test_execute_sql_readonly_local_fallback - TypeError: cannot unpack non-iterable coroutine object
FAILED tests/test_llm_service.py::test_llm_service_valid_query
FAILED tests/test_query.py::test_query_generate_endpoint_with_auth
```
- Impact: `pytest` fails out of the box because existing tests still expect `google.generativeai`, sync `execute_sql_readonly`, and old auth error messages/tokens.
- Suggested fix: Update the test mocks and assertions to match Groq, async `execute_sql_readonly`, and the current auth responses.

### [ID: F-015] [Severity: LOW] /docs and /openapi.json exposed unconditionally in production
- Area: D
- File: apps/api/app/main.py:20
- Evidence:
```python
app = FastAPI(title=settings.PROJECT_NAME, lifespan=lifespan)
```
- Impact: Interactive Swagger UI (`/docs`) and full OpenAPI schema (`/openapi.json`) are publicly accessible in production.
- Suggested fix: Disable `docs_url` and `redoc_url` when an `ENVIRONMENT=production` setting is active.

### [ID: F-016] [Severity: LOW] bcrypt password truncation slices characters instead of UTF-8 bytes
- Area: D
- File: apps/api/app/services/auth_service.py:15-18
- Evidence:
```python
def get_password_hash(password: str) -> str:
    pwd_bytes = password[:72].encode('utf-8')
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(pwd_bytes, salt).decode('utf-8')
```
- Impact: A password with multi-byte UTF-8 characters (e.g., emojis) under 72 characters can exceed 72 bytes after encoding and raise a `ValueError` in `bcrypt`.
- Suggested fix: Slice after encoding (`password.encode('utf-8')[:72]`).

### [ID: F-017] [Severity: LOW] Base.metadata.create_all runs on every application startup
- Area: F
- File: apps/api/app/main.py:13-14
- Evidence:
```python
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
```
- Impact: Running `create_all` on every production startup can mask missing Alembic migrations and add startup latency.
- Suggested fix: Rely on `alembic upgrade head` in deployment rather than `create_all` in `lifespan`.

### [ID: F-018] [Severity: LOW] No 401 response interceptor in frontend API client
- Area: G
- File: apps/web/src/services/api.ts:13-22
- Evidence:
```ts
apiClient.interceptors.request.use((config) => {
  const token = localStorage.getItem('queryspeak_access_token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
```
- Impact: When a user's JWT expires, API calls fail with 401 without clearing the stale token or prompting re-authentication.
- Suggested fix: Add an `apiClient.interceptors.response` handler that clears `queryspeak_access_token` on HTTP 401.

### [ID: F-019] [Severity: LOW] Unpinned dependencies in apps/api/requirements.txt
- Area: H
- File: apps/api/requirements.txt:1-17
- Evidence:
```text
fastapi
uvicorn[standard]
pydantic-settings
```
- Impact: Only `sqlglot==30.38.0` is pinned; future upstream releases could introduce breaking changes on clean builds.
- Suggested fix: Pin tested versions (e.g. `==` or `~=`) for all dependencies in `requirements.txt`.

## 3. Unverified suspicions
- `apps/api/tests/test_db_ssl.py:16-23`: `test_execute_sql_readonly_configured_db_error_propagation` did not raise because `execute_sql_readonly` became `async def` and was not awaited; live Aiven/Supabase SSL error propagation was not tested against a live DB in this audit.
- `apps/api/app/services/datasets.py` / `apps/api/app/services/write_plans.py`: Live PostgreSQL queries (`pg_database_size`, `jsonb_populate_recordset`, `ALTER ROLE`, RLS) were not executed against a live Supabase instance during this read-only audit.

## 4. Areas checked with no problem found
- **Area A (SQL safety)**: All user and LLM SQL paths in `query.py`, `write_plans.py`, and `llm_service.py` pass through `check_sql()` and execute only `guard.sql` with strict `demo`/`sandbox` isolation (`u_<current_user.id>`).
- **Area B (Plan JWT & replay/typed-confirm)**: `confirm_sandbox_write` pins `ALGORITHM = "HS256"`, validates `exp`, checks `sub == str(user_id)`, enforces exact `confirm_text == guard.confirm_phrase`, uses atomic `UPDATE ... WHERE status='planned' RETURNING id` replay protection, and enforces 30/hour and 10,000-row limits server-side.
- **Area C (Sandbox provisioning & identifier validation)**: `derive_password` uses HMAC-SHA256 hex, `sandbox_engine` uses `NullPool` with SSL and `statement_cache_size=0`, and `DELETE`/`restore`/`import` validate table names against strict regexes and reserved prefixes.
- **Area D (CORS & secrets)**: `BACKEND_CORS_ORIGINS` uses explicit origins (not `*`), `SECRET_KEY` and `GROQ_API_KEY` have no default fallbacks, and no `.env` files are tracked in git (`git ls-files "*env*"`).
- **Area E (LLM cache & JSON retry)**: Cache keys include `(source, normalized_question, schema_hash)` with a 200-entry LRU bound, and JSON parse retry is bounded to 1 retry.
- **Area F (Migrations & database.py)**: `database.py` uses `postgresql+asyncpg` with permissive `ssl_context` for Supabase.
- **Area G (Frontend XSS & voice safety)**: No `dangerouslySetInnerHTML` is used, and voice recognition only populates the transcript box without auto-submitting or auto-confirming.
- **Area H (Keep-alive workflow)**: `.github/workflows/keep-alive.yml` pings `https://${{ vars.RAILWAY_URL }}/health/db` on a 10-minute cron.
