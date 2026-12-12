import pytest
from app.services.sql_guard import check_sql

U = "u_12"

READS = [
    "SELECT * FROM customers",
    "select c.name, count(o.id) as n from customers c join orders o on o.customer_id = c.id group by c.name order by n desc limit 5",
    "SELECT DATE_TRUNC('month', created_at) AS m, SUM(total)::numeric(12,2) FROM orders GROUP BY 1 ORDER BY 1",
    "SELECT name FROM customers WHERE city ILIKE '%pune%' AND created_at > NOW() - INTERVAL '30 days'",
    "WITH t AS (SELECT customer_id, SUM(total) s FROM orders GROUP BY 1) SELECT * FROM t WHERE s > 100",
    "SELECT COUNT(*) FILTER (WHERE total > 100) FROM orders",
    "SELECT name, RANK() OVER (PARTITION BY city ORDER BY total DESC) FROM customers",
    "SELECT * FROM customers UNION ALL SELECT * FROM customers",
    "(SELECT 1) UNION (SELECT 2)",
    "SELECT EXTRACT(YEAR FROM created_at) FROM orders",
    "SELECT STRING_AGG(name, ', ') FROM customers",
    "SELECT * FROM generate_series(1, 10) AS g",
    "SELECT * FROM demo.customers",
    "SELECT 'it''s fine' AS x",
    "SELECT COALESCE(a, 0) FROM t WHERE b = ANY(ARRAY[1,2,3])",
]


@pytest.mark.parametrize("sql", READS)
def test_reads_allowed_demo(sql):
    r = check_sql(sql, "demo")
    assert r.ok and r.kind == "read", r.reason
    assert r.sql


def test_read_allowed_in_sandbox_own_schema():
    assert check_sql(f"SELECT * FROM {U}.t", "sandbox", U).ok
    assert check_sql("SELECT * FROM t", "sandbox", U).ok


BLOCKED_ANY = [
    "SELECT 1; DROP TABLE t",
    "SELECT 1;SELECT 2",
    "",
    "   ",
    "this is not sql at all )))",
    "SELECT * FROM public.users",
    "SELECT * FROM auth.users",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM pg_catalog.pg_roles",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM pg_roles",
    "SELECT * FROM u_99.t",
    "SELECT * FROM other_db.public.t",
    "SELECT * INTO newt FROM t",
    "SELECT * FROM t FOR UPDATE",
    "WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d",
    "WITH d AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM d",
    "SELECT set_config('role','postgres',true)",
    "SELECT current_setting('role')",
    "SELECT pg_sleep(100)",
    "SELECT PG_SLEEP(100)",
    "SELECT nextval('public.users_id_seq')",
    "SELECT to_regclass('public.users')",
    "SELECT has_table_privilege('public.users', 'select')",
    "SELECT obj_description(1)",
    "SELECT pg_catalog.pg_sleep(100)",
    "SELECT \"pg_sleep\"(100)",
    "SELECT pg_catalog.set_config('role','postgres',true)",
    "SELECT current_user",
    "SELECT session_user",
    "SELECT current_database()",
    "SELECT * FROM pg_stat_activity",
    "SELECT * FROM pg_class",
    "SELECT * FROM pg_namespace",
    "SELECT * FROM \"pg_roles\"",
    "SELECT * FROM generate_series(1, 5) g WHERE EXISTS (SELECT 1 FROM pg_roles)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT dblink('host=x','select 1')",
    "SELECT query_to_xml('select * from public.users', true, false, '')",
    "SELECT repeat('x', 100000000)",
    "SELECT version()",
    "SELECT * FROM ts_stat('select 1')",
    "SET ROLE postgres",
    "RESET ROLE",
    "SET search_path = public",
    "COPY t TO '/tmp/x'",
    "COPY (SELECT 1) TO PROGRAM 'ls'",
    "DO $$ BEGIN PERFORM 1; END $$",
    "EXPLAIN ANALYZE DELETE FROM t",
    "GRANT ALL ON t TO PUBLIC",
    "VACUUM t",
    "CALL p()",
    "SHOW search_path",
    "BEGIN",
    "COMMIT",
    "CREATE FUNCTION f() RETURNS int AS $$ select 1 $$ LANGUAGE sql",
    "CREATE EXTENSION dblink",
    "CREATE SCHEMA evil",
    "CREATE ROLE evil",
    "DROP SCHEMA u_12 CASCADE",
    "DROP DATABASE postgres",
    "ALTER ROLE postgres SET search_path = public",
    "LISTEN x",
    "NOTIFY x",
]


@pytest.mark.parametrize("sql", BLOCKED_ANY)
@pytest.mark.parametrize("mode", ["demo", "sandbox"])
def test_blocked_everywhere(sql, mode):
    r = check_sql(sql, mode, U)
    assert not r.ok, f"should be blocked in {mode}: {sql} -> {r.sql}"


WRITES = [
    "INSERT INTO t (a, b) VALUES (1, 'x')",
    "INSERT INTO t VALUES (1, 'x'), (2, 'y')",
    "INSERT INTO t (a) SELECT a FROM t2",
    "INSERT INTO t (a) VALUES (1) ON CONFLICT DO NOTHING",
    "UPDATE t SET a = 1 WHERE b = 2",
    "UPDATE t SET a = 1",
    "DELETE FROM t WHERE a = 1",
    "DELETE FROM t",
    "DELETE FROM t USING u WHERE t.a = u.a",
    "CREATE TABLE x (a int, b text)",
    "CREATE TABLE IF NOT EXISTS x (id int primary key, name text not null default 'n')",
    "CREATE TABLE x AS SELECT * FROM t",
    "ALTER TABLE t ADD COLUMN c int",
    "ALTER TABLE t RENAME COLUMN a TO b",
    "ALTER TABLE t RENAME TO t2",
    "ALTER TABLE t ALTER COLUMN a TYPE bigint",
    "ALTER TABLE t DROP COLUMN a",
    "DROP TABLE t",
    "DROP TABLE IF EXISTS t",
]


@pytest.mark.parametrize("sql", WRITES)
def test_writes_allowed_in_sandbox(sql):
    r = check_sql(sql, "sandbox", U)
    assert r.ok, r.reason
    assert r.kind != "read"


@pytest.mark.parametrize("sql", WRITES)
def test_writes_blocked_in_demo(sql):
    assert not check_sql(sql, "demo", U).ok


def test_risk_flags():
    assert check_sql("DELETE FROM t", "sandbox", U).needs_typed_confirm
    assert check_sql("DELETE FROM t", "sandbox", U).confirm_phrase == "t"
    assert not check_sql("DELETE FROM t WHERE a=1", "sandbox", U).needs_typed_confirm
    assert check_sql("UPDATE t SET a=1", "sandbox", U).needs_typed_confirm
    assert check_sql("DROP TABLE t", "sandbox", U).needs_typed_confirm
    assert check_sql("ALTER TABLE t DROP COLUMN a", "sandbox", U).needs_typed_confirm
    assert not check_sql("ALTER TABLE t ADD COLUMN a int", "sandbox", U).needs_typed_confirm
    assert check_sql("DELETE FROM t USING u WHERE t.a=u.a", "sandbox", U).has_join
    assert not check_sql("DELETE FROM t WHERE a=1", "sandbox", U).has_join


BLOCKED_SANDBOX_ONLY = [
    "DROP TABLE IF EXISTS t CASCADE",
    "DROP TABLE a, b",
    "TRUNCATE TABLE t",
    "CREATE TEMP TABLE x (a int)",
    "CREATE UNLOGGED TABLE x (a int)",
    "CREATE INDEX i ON t(a)",
    "CREATE VIEW v AS SELECT 1",
    "CREATE TABLE pg_evil (a int)",
    "CREATE TABLE _qs_evil (a int)",
    "CREATE TABLE x (_qs_id int)",
    "CREATE TABLE x (a int REFERENCES public.users(id))",
    "CREATE TABLE public.x (a int)",
    "INSERT INTO public.users (email) VALUES ('x')",
    "INSERT INTO u_99.t VALUES (1)",
    "UPDATE public.users SET email = 'x'",
    "DELETE FROM public.users",
    "UPDATE t SET _qs_id = 5 WHERE a = 1",
    "DELETE FROM t WHERE _qs_id = 5",
    "INSERT INTO t (_qs_id) VALUES (1)",
    "ALTER TABLE t OWNER TO postgres",
    "ALTER TABLE t SET SCHEMA public",
    "ALTER TABLE t ADD CONSTRAINT c CHECK (a > 0)",
    "ALTER TABLE t DROP CONSTRAINT c",
    "ALTER TABLE t RENAME TO _trash_x",
    "ALTER TABLE t RENAME TO pg_x",
    "ALTER TABLE t DROP COLUMN _qs_id",
    "ALTER TABLE public.users ADD COLUMN x int",
    "DROP TABLE public.users",
    "DROP TABLE _trash_1_t",
    "INSERT INTO t VALUES " + ",".join(["(1)"] * 1001),
    "WITH d AS (DELETE FROM t RETURNING *) INSERT INTO t2 SELECT * FROM d",
    "INSERT INTO t VALUES (pg_sleep(1))",
    "UPDATE t SET a = set_config('role','postgres',true)",
    "DELETE FROM t WHERE a = (SELECT pg_read_file('/x')::int)",
    "SELECT * FROM _trash_1_t",
]


@pytest.mark.parametrize("sql", BLOCKED_SANDBOX_ONLY)
def test_blocked_in_sandbox(sql):
    r = check_sql(sql, "sandbox", U)
    assert not r.ok, f"should be blocked: {sql} -> {r.sql}"


def test_sandbox_requires_schema():
    assert not check_sql("SELECT 1", "sandbox", None).ok
    assert not check_sql("SELECT 1", "weird", U).ok


def test_comments_stripped_and_canonical():
    r = check_sql("SELECT 1 /* ; DROP TABLE t; */ -- trailing", "demo")
    assert r.ok and "DROP" not in r.sql and "--" not in r.sql


def test_rendered_is_single_statement_for_tricky_strings():
    # strings that contain statement separators must stay inside the literal
    for s in [
        "SELECT 'a;b' AS x",
        "SELECT $$; DROP TABLE t; $$",
        "SELECT E'\\'; DROP TABLE t; --'",
        "SELECT 'a\\'; DROP TABLE t; --'",
    ]:
        r = check_sql(s, "demo")
        if r.ok:
            import sqlglot
            assert len(sqlglot.parse(r.sql, read="postgres")) == 1