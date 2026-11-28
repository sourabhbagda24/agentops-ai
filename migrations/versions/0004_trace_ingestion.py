"""external trace ingestion tables (trace_spans, trace_feedback)

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

POLICY = "tenant_isolation"
NEW_TABLES = ("trace_spans", "trace_feedback")


def upgrade() -> None:
    op.create_table(
        "trace_spans",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("organization_id", sa.String(length=36), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("project", sa.String(length=80), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("span_id", sa.String(length=64), nullable=False),
        sa.Column("parent_id", sa.String(length=64), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("output_text", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("provider", sa.String(length=40), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.UniqueConstraint("organization_id", "trace_id", "span_id", name="uq_trace_span"),
    )
    op.create_index("ix_trace_spans_organization_id", "trace_spans", ["organization_id"])
    op.create_index("ix_trace_spans_trace_id", "trace_spans", ["trace_id"])
    op.create_index("ix_trace_spans_org_project_started", "trace_spans", ["organization_id", "project", "started_at"])

    op.create_table(
        "trace_feedback",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("organization_id", sa.String(length=36), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
    )
    op.create_index("ix_trace_feedback_organization_id", "trace_feedback", ["organization_id"])
    op.create_index("ix_trace_feedback_trace_id", "trace_feedback", ["trace_id"])

    # migration 0002 only covered the tables that existed then, so enable tenant isolation for the new ones here
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for t in NEW_TABLES:
            op.execute(f'ALTER TABLE "{t}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'DROP POLICY IF EXISTS {POLICY} ON "{t}"')
            op.execute(
                f'CREATE POLICY {POLICY} ON "{t}" USING ('
                f"organization_id = current_setting('app.current_org', true) OR current_setting('app.bypass_rls', true) = 'on') "
                f"WITH CHECK (organization_id = current_setting('app.current_org', true) OR current_setting('app.bypass_rls', true) = 'on')"
            )


def downgrade() -> None:
    op.drop_table("trace_feedback")
    op.drop_table("trace_spans")