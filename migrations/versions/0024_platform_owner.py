"""Add separately scoped global platform-owner grants.

Revision ID: 0024_platform_owner
Revises: 0023_expiry_alerts
"""

# ruff: noqa: I001
from alembic import op
import sqlalchemy as sa


revision = "0024_platform_owner"
down_revision = "0023_expiry_alerts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "platform_owners",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("granted_by", sa.String(length=120), nullable=False, server_default="operator"),
        sa.PrimaryKeyConstraint("user_id", name="pk_platform_owners"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.execute("ALTER TABLE platform_owners ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE platform_owners FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT ON platform_owners TO sales_dash_app")
    op.execute("""
        CREATE POLICY platform_owner_read_self ON platform_owners
        FOR SELECT TO sales_dash_app
        USING (
            user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        )
    """)
    op.execute("""
        CREATE POLICY platform_owner_operator_access ON platform_owners
        FOR ALL TO PUBLIC
        USING (
            current_user = (
                SELECT pg_catalog.pg_get_userbyid(relowner)
                FROM pg_catalog.pg_class
                WHERE oid = 'platform_owners'::regclass
            )
        )
        WITH CHECK (
            current_user = (
                SELECT pg_catalog.pg_get_userbyid(relowner)
                FROM pg_catalog.pg_class
                WHERE oid = 'platform_owners'::regclass
            )
        )
    """)


def downgrade():
    op.execute("DROP POLICY IF EXISTS platform_owner_operator_access ON platform_owners")
    op.execute("DROP POLICY IF EXISTS platform_owner_read_self ON platform_owners")
    op.execute("REVOKE SELECT ON platform_owners FROM sales_dash_app")
    op.drop_table("platform_owners")
