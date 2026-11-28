"""Optional PostgreSQL row level security (tenant isolation defence-in-depth).

No-op on SQLite. Policies read `app.current_org` / `app.bypass_rls`, which the app sets per transaction when ENABLE_RLS=true.
RLS does not apply to the table owner or superusers: run the API as a separate, non-owner role (see docs/security.md).

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

POLICY = "tenant_isolation"


def _tables(bind) -> list[str]:
    insp = sa.inspect(bind)
    return [t for t in insp.get_table_names() if any(c["name"] == "organization_id" for c in insp.get_columns(t))]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for t in _tables(bind):
        op.execute(f'ALTER TABLE "{t}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS {POLICY} ON "{t}"')
        op.execute(
            f'CREATE POLICY {POLICY} ON "{t}" USING ('
            f"organization_id = current_setting('app.current_org', true) OR current_setting('app.bypass_rls', true) = 'on') "
            f"WITH CHECK (organization_id = current_setting('app.current_org', true) OR current_setting('app.bypass_rls', true) = 'on')"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for t in _tables(bind):
        op.execute(f'DROP POLICY IF EXISTS {POLICY} ON "{t}"')
        op.execute(f'ALTER TABLE "{t}" DISABLE ROW LEVEL SECURITY')
