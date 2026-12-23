"""source notifications: a user's opt-in to "new data is available" emails, per source

Revision ID: e5b9d3a7c1f4
Revises: c4e7a1d9b2f6
"""
from alembic import op
import sqlalchemy as sa

revision = 'e5b9d3a7c1f4'
down_revision = 'c4e7a1d9b2f6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "source_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_key", sa.String(64), nullable=False),
        sa.Column("notified_run_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("user_id", "source_key", name="uq_source_notifications_user_source"),
    )
    op.create_index("ix_source_notifications_user_id", "source_notifications", ["user_id"])


def downgrade():
    op.drop_index("ix_source_notifications_user_id", table_name="source_notifications")
    op.drop_table("source_notifications")
