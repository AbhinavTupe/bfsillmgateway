"""Add prompt-injection metadata to audit events.

Revision ID: 20261210_0004
Revises: 20261208_0003
Create Date: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision = "20261210_0004"
down_revision = "20261208_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "audit_events",
        sa.Column(
            "injection_action",
            sa.Text(),
            server_default="none",
            nullable=False,
        ),
    )
    op.add_column(
        "audit_events",
        sa.Column(
            "injection_rule_ids",
            sa.JSON(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("audit_events", "injection_rule_ids")
    op.drop_column("audit_events", "injection_action")
