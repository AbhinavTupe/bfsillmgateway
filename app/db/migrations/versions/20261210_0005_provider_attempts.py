"""Add provider attempt metadata to audit events.

Revision ID: 20261210_0005
Revises: 20261210_0004
Create Date: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision = "20261210_0005"
down_revision = "20261210_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "audit_events",
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "audit_events",
        sa.Column(
            "providers_tried",
            sa.JSON(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("audit_events", "providers_tried")
    op.drop_column("audit_events", "attempts")
