"""Add team budgets and audited request cost.

Revision ID: 20261208_0003
Revises: 20261208_0002
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op

revision = "20261208_0003"
down_revision = "20261208_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("monthly_budget_usd", sa.Numeric(14, 6), nullable=True))
    op.add_column("audit_events", sa.Column("cost_usd", sa.Numeric(18, 6), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_events", "cost_usd")
    op.drop_column("teams", "monthly_budget_usd")
