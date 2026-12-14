"""Add audit_log and undo_log tables with RLS

Revision ID: 003_audit_and_undo_logs
Revises: 002_make_connection_id_nullable
Create Date: 2026-12-15 00:00:00.000000

"""
from typing import Sequence, Union
from alembic import op

revision: str = '003_audit_and_undo_logs'
down_revision: Union[str, None] = '002_make_connection_id_nullable'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.audit_log (
            id serial primary key,
            user_id integer not null,
            plan_id uuid not null unique,
            kind text not null,
            table_name text,
            sql text not null,
            status text not null default 'planned',
            rowcount integer,
            created_at timestamptz not null default now()
        );
    """)
    op.execute("""
        CREATE TABLE public.undo_log (
            id serial primary key,
            user_id integer not null,
            audit_id integer references public.audit_log(id),
            kind text not null,
            table_name text not null,
            payload jsonb,
            created_at timestamptz not null default now(),
            undone_at timestamptz
        );
    """)
    op.execute("ALTER TABLE public.audit_log ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE public.undo_log ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.undo_log;")
    op.execute("DROP TABLE IF EXISTS public.audit_log;")
