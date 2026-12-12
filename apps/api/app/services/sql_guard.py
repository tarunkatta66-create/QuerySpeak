"""AST based SQL policy for QuerySpeak (tested with sqlglot==30.38.0).

check_sql(raw_sql, mode, own_schema) -> GuardResult
  mode "demo"    : read only, schema "demo" only
  mode "sandbox" : read + write inside own_schema only
The LLM output is never trusted: we parse it, classify it from the AST, enforce the
policy and return a re-rendered canonical statement (comments stripped) that is the
only thing allowed to reach the database.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_INSERT_ROWS = 1000
RESERVED_PREFIXES = ("pg_", "_qs", "_trash", "sql_")
DENY_FUNC_EXACT = {
    "set_config", "current_setting", "repeat", "ts_stat", "version",
    "current_user", "session_user", "current_database", "current_schema",
    "current_schemas", "inet_server_addr", "inet_client_addr",
}
DENY_FUNC_EXACT |= {"nextval", "setval", "currval", "lastval", "format_type", "row_security_active"}
DENY_FUNC_PREFIX = ("pg_", "lo_", "dblink", "txid_", "inet_", "has_", "to_reg", "obj_", "col_", "shobj_")
DENY_FUNC_CONTAINS = ("_to_xml", "to_xmlschema")

_READ_ROOTS = tuple(
    getattr(exp, n) for n in ("Select", "SetOperation", "Union", "Subquery", "Values") if hasattr(exp, n)
)
_FORBIDDEN_NESTED = tuple(
    getattr(exp, n)
    for n in ("Insert", "Update", "Delete", "Create", "Drop", "Alter", "Merge", "Command",
              "Copy", "TruncateTable", "Grant", "Revoke", "Set", "Transaction", "Use",
              "Commit", "Rollback", "Analyze", "Pragma", "Describe", "Show", "Declare")
    if hasattr(exp, n)
)
_ALLOWED_ALTER_ACTIONS = tuple(
    getattr(exp, n) for n in ("ColumnDef", "AlterColumn", "RenameColumn", "AlterRename", "Drop")
    if hasattr(exp, n)
)


@dataclass
class GuardResult:
    ok: bool
    kind: str = "blocked"   # read|insert|update|delete|create_table|alter_table|drop_table|blocked
    sql: str = ""           # canonical single statement (only if ok)
    table: str | None = None
    has_where: bool = True
    has_join: bool = False  # UPDATE ... FROM / DELETE ... USING (undo disabled)
    risk: str = "low"       # low|medium|high
    needs_typed_confirm: bool = False
    confirm_phrase: str | None = None
    insert_rows: int = 0
    reason: str | None = None


def _block(reason: str) -> GuardResult:
    return GuardResult(ok=False, kind="blocked", reason=reason)


def _target_table(st: exp.Expression) -> exp.Table | None:
    node = st.args.get("this")
    if isinstance(node, exp.Schema):
        node = node.this
    return node if isinstance(node, exp.Table) else None


def _func_names(node: exp.Expression) -> set[str]:
    """All names a function node may go by (AST name + how it renders in Postgres)."""
    names: set[str] = set()
    if isinstance(node, exp.Anonymous):
        names.add(str(node.name).lower())
    else:
        try:
            names.add(str(node.sql_name()).lower())
        except Exception:  # pragma: no cover
            pass
    try:
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)", node.sql(dialect="postgres"))
        if m:
            names.add(m.group(1).lower())
    except Exception:  # pragma: no cover
        pass
    return names


def _check_tree(st: exp.Expression, allowed_schemas: set[str]) -> str | None:
    for n in st.walk():
        if n is not st and isinstance(n, _FORBIDDEN_NESTED):
            # ALTER TABLE ... DROP COLUMN legitimately holds a Drop action node
            if isinstance(n, exp.Drop) and isinstance(st, exp.Alter) and n.parent is st:
                continue
            return "Nested or unsupported statement inside the query."
        if isinstance(n, exp.Table):
            if n.args.get("catalog"):
                return "Cross-database references are not allowed."
            db = (n.db or "").lower()
            if db and db not in allowed_schemas:
                return f"Schema '{n.db}' is not accessible."
            name = (n.name or "").lower()
            if name.startswith(RESERVED_PREFIXES):
                return f"Table name '{n.name}' is reserved."
        if isinstance(n, exp.Select):
            if n.args.get("into"):
                return "SELECT ... INTO is not allowed."
            if n.args.get("locks"):
                return "Row locking (FOR UPDATE/SHARE) is not allowed."
        if isinstance(n, exp.Func):
            for fn in _func_names(n):
                if (fn in DENY_FUNC_EXACT or fn.startswith(DENY_FUNC_PREFIX)
                        or any(s in fn for s in DENY_FUNC_CONTAINS)):
                    return f"Function '{fn}' is not allowed."
    return None


def _has_qs_identifier(st: exp.Expression) -> bool:
    return any(str(i.name).lower().startswith(("_qs", "_trash")) for i in st.find_all(exp.Identifier))


def check_sql(raw_sql: str, mode: str = "demo", own_schema: str | None = None) -> GuardResult:
    if not isinstance(raw_sql, str) or not raw_sql.strip():
        return _block("Empty SQL.")
    if len(raw_sql) > 20000:
        return _block("SQL is too long.")
    if mode not in ("demo", "sandbox"):
        return _block("Invalid mode.")
    if mode == "sandbox" and not own_schema:
        return _block("Sandbox schema missing.")

    try:
        stmts = [s for s in sqlglot.parse(raw_sql, read="postgres") if s is not None]
    except Exception:
        return _block("Could not understand this SQL.")
    if len(stmts) != 1:
        return _block("Only one SQL statement is allowed at a time.")
    st = stmts[0]

    allowed = {"demo"} if mode == "demo" else {str(own_schema).lower()}
    bad = _check_tree(st, allowed)
    if bad:
        return _block(bad)

    res: GuardResult
    if isinstance(st, _READ_ROOTS):
        res = GuardResult(ok=True, kind="read")
    elif mode == "demo":
        return _block("Demo data is read-only. Switch to My Workspace to change data.")
    elif _has_qs_identifier(st):
        return _block("Names starting with _qs or _trash are reserved.")
    elif isinstance(st, exp.Insert):
        t = _target_table(st)
        if t is None:
            return _block("Could not find the INSERT target table.")
        vals = st.args.get("expression")
        n_rows = len(vals.expressions) if isinstance(vals, exp.Values) else 0
        if n_rows > MAX_INSERT_ROWS:
            return _block(f"Too many rows in one INSERT (max {MAX_INSERT_ROWS}).")
        res = GuardResult(ok=True, kind="insert", table=t.name, insert_rows=n_rows)
    elif isinstance(st, (exp.Update, exp.Delete)):
        t = _target_table(st)
        if t is None:
            return _block("Could not find the target table.")
        kind = "update" if isinstance(st, exp.Update) else "delete"
        has_where = st.args.get("where") is not None
        has_join = bool(st.args.get("from_") or st.args.get("from") or st.args.get("using"))
        res = GuardResult(
            ok=True, kind=kind, table=t.name, has_where=has_where, has_join=has_join,
            risk="medium" if has_where else "high",
            needs_typed_confirm=not has_where,
            confirm_phrase=None if has_where else t.name,
        )
    elif isinstance(st, exp.Create):
        if str(st.args.get("kind")).upper() != "TABLE":
            return _block("Only CREATE TABLE is supported.")
        props = st.args.get("properties")
        if props is not None and props.expressions:
            return _block("CREATE TABLE options (TEMP, UNLOGGED, WITH, INHERITS...) are not supported.")
        t = _target_table(st)
        if t is None:
            return _block("Could not find the new table name.")
        res = GuardResult(ok=True, kind="create_table", table=t.name, risk="medium")
    elif isinstance(st, exp.Alter):
        if str(st.args.get("kind")).upper() != "TABLE":
            return _block("Only ALTER TABLE is supported.")
        actions = st.args.get("actions") or []
        if not actions:
            return _block("Unsupported ALTER TABLE.")
        destructive = False
        for a in actions:
            if not isinstance(a, _ALLOWED_ALTER_ACTIONS):
                return _block("Only ADD COLUMN, RENAME, ALTER COLUMN and DROP COLUMN are supported.")
            if isinstance(a, exp.Drop):
                if str(a.args.get("kind")).upper() != "COLUMN":
                    return _block("Only DROP COLUMN is supported inside ALTER TABLE.")
                destructive = True
        t = _target_table(st)
        if t is None:
            return _block("Could not find the ALTER target table.")
        res = GuardResult(
            ok=True, kind="alter_table", table=t.name,
            risk="high" if destructive else "medium",
            needs_typed_confirm=destructive, confirm_phrase=t.name if destructive else None,
        )
    elif isinstance(st, exp.Drop):
        if str(st.args.get("kind")).upper() != "TABLE":
            return _block("Only DROP TABLE is supported.")
        tables = list(st.find_all(exp.Table))
        if len(tables) != 1:
            return _block("Drop one table at a time.")
        if st.args.get("cascade"):
            return _block("DROP ... CASCADE is not allowed.")
        res = GuardResult(
            ok=True, kind="drop_table", table=tables[0].name, risk="high",
            needs_typed_confirm=True, confirm_phrase=tables[0].name,
        )
    elif isinstance(st, exp.TruncateTable):
        return _block("TRUNCATE is not supported. Use DELETE FROM <table> (needs confirmation).")
    else:
        return _block("This kind of statement is not allowed.")

    try:
        rendered = st.sql(dialect="postgres", comments=False)
        again = [s for s in sqlglot.parse(rendered, read="postgres") if s is not None]
    except Exception:
        return _block("Could not safely re-render this SQL.")
    if len(again) != 1 or again[0] != st:
        return _block("Ambiguous SQL. Please rephrase.")
    res.sql = rendered
    return res


# --------------------------------------------------------------------------- helpers
def build_preimage(canonical_sql: str) -> tuple[str, str] | None:
    """For UPDATE/DELETE without joins: (select_rows_as_jsonb_sql, count_sql) over the same WHERE.
    Returns None when not applicable (joins, INSERT, DDL)."""
    st = sqlglot.parse_one(canonical_sql, read="postgres")
    if not isinstance(st, (exp.Update, exp.Delete)):
        return None
    if st.args.get("from_") or st.args.get("from") or st.args.get("using"):
        return None
    table = st.args.get("this")
    if not isinstance(table, exp.Table):
        return None
    ref = table.alias or table.name
    where = st.args.get("where")
    rows = exp.select(exp.func("to_jsonb", exp.column(ref, quoted=False)).as_("r")).from_(table.copy())
    cnt = exp.select(exp.Count(this=exp.Star()).as_("n")).from_(table.copy())
    if where is not None:
        rows = rows.where(where.this.copy())
        cnt = cnt.where(where.this.copy())
    return rows.sql(dialect="postgres"), cnt.sql(dialect="postgres")


def add_returning_id(canonical_sql: str) -> str:
    """INSERT ... RETURNING _qs_id (replaces any RETURNING clause) so the insert can be undone."""
    st = sqlglot.parse_one(canonical_sql, read="postgres")
    if not isinstance(st, exp.Insert):
        return canonical_sql
    st.set("returning", exp.Returning(expressions=[exp.column("_qs_id")]))
    return st.sql(dialect="postgres", comments=False)
