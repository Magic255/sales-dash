"""Add a company-level expiry warning window.

Revision ID: 0024_expiry_warning_days
Revises: 0025_email_verify_one_active
"""

# ruff: noqa: I001
from alembic import op
import sqlalchemy as sa


revision = "0024_expiry_warning_days"
down_revision = "0025_email_verify_one_active"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "companies",
        sa.Column(
            "expiry_warning_days",
            sa.Integer(),
            nullable=False,
            server_default="30",
        ),
    )
    op.create_check_constraint(
        "expiry_warning_days_range",
        "companies",
        "expiry_warning_days >= 1 AND expiry_warning_days <= 180",
    )
    # The runtime role may change this one setting through the existing
    # company-admin API; no broader table privilege is granted.
    op.execute(
        "GRANT UPDATE (expiry_warning_days) ON companies TO sales_dash_app"
    )


def downgrade():
    op.execute(
        "REVOKE UPDATE (expiry_warning_days) ON companies FROM sales_dash_app"
    )
    op.drop_constraint(
        "expiry_warning_days_range", "companies", type_="check"
    )
    op.drop_column("companies", "expiry_warning_days")
