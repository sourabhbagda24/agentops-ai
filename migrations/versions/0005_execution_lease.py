"""execution leases (lease_owner, lease_expires_at) so several workers can share one database safely

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflow_executions", sa.Column("lease_owner", sa.String(length=80), nullable=True))
    op.add_column("workflow_executions", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("workflow_executions", "lease_expires_at")
    op.drop_column("workflow_executions", "lease_owner")