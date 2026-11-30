"""Add a least-privilege worker and daily batch-expiry digest state.

Revision ID: 0025_daily_expiry_digests
Revises: 0024_expiry_warning_days
"""
# ruff: noqa: I001
from alembic import op
import sqlalchemy as sa


revision = "0025_daily_expiry_digests"
down_revision = "0024_expiry_warning_days"
branch_labels = None
depends_on = None


def upgrade():
    # This role has no login until an operator provisions a dedicated password.
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles
                WHERE rolname = 'sales_dash_expiry_worker'
            ) THEN
                CREATE ROLE sales_dash_expiry_worker
                    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
                    NOINHERIT NOREPLICATION;
            END IF;
        END
        $$;
    """)

    op.create_table(
        "inventory_expiry_alert_states",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("alert_state", sa.String(length=20), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "company_id", "batch_id",
            name="pk_inventory_expiry_alert_states",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="CASCADE",
            name="fk_expiry_alert_states_batch_same_company",
        ),
        sa.CheckConstraint(
            "alert_state IN ('inactive', 'available', 'expiring_soon', 'expired')",
            name="expiry_alert_state_supported",
        ),
    )
    op.create_index(
        "ix_expiry_alert_states_company_state",
        "inventory_expiry_alert_states",
        ["company_id", "alert_state"],
    )

    op.drop_constraint(
        "notification_type_is_supported", "app_notifications", type_="check"
    )
    op.create_check_constraint(
        "notification_type_is_supported",
        "app_notifications",
        "notification_type IN ("
        "'discount_approval_requested', 'discount_approval_decided', "
        "'inventory_batch_expiring', 'inventory_batch_expired', "
        "'inventory_expiry_digest')",
    )

    op.execute(
        "ALTER TABLE inventory_expiry_alert_states ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE inventory_expiry_alert_states FORCE ROW LEVEL SECURITY"
    )
    op.execute("""
        CREATE POLICY expiry_worker_company_dispatch
        ON companies FOR SELECT TO sales_dash_expiry_worker
        USING (true)
    """)
    for table in ("products", "stock_batches", "stock_movements"):
        op.execute(f"""
            CREATE POLICY expiry_worker_{table}_tenant_select
            ON {table} FOR SELECT TO sales_dash_expiry_worker
            USING (
                company_id =
                NULLIF(current_setting('app.current_company_id', true), '')::uuid
            )
        """)
    op.execute("""
        CREATE POLICY expiry_worker_company_memberships_tenant_select
        ON company_memberships FOR SELECT TO sales_dash_expiry_worker
        USING (
            company_id =
                NULLIF(current_setting('app.current_company_id', true), '')::uuid
            AND role IN ('admin', 'manager')
            AND status = 'active'
        )
    """)
    op.execute("""
        CREATE POLICY expiry_worker_state_tenant_access
        ON inventory_expiry_alert_states
        FOR ALL TO sales_dash_expiry_worker
        USING (
            company_id =
                NULLIF(current_setting('app.current_company_id', true), '')::uuid
        )
        WITH CHECK (
            company_id =
                NULLIF(current_setting('app.current_company_id', true), '')::uuid
        )
    """)
    op.execute("""
        CREATE POLICY expiry_worker_notification_insert
        ON app_notifications
        FOR INSERT TO sales_dash_expiry_worker
        WITH CHECK (
            company_id =
                NULLIF(current_setting('app.current_company_id', true), '')::uuid
            AND recipient_user_id IN (
                SELECT user_id
                FROM company_memberships
                WHERE company_id =
                    NULLIF(current_setting('app.current_company_id', true), '')::uuid
                  AND role IN ('admin', 'manager')
                  AND status = 'active'
            )
        )
    """)

    op.execute("""
        DO $$
        BEGIN
            EXECUTE format(
                'GRANT CONNECT ON DATABASE %I TO sales_dash_expiry_worker',
                current_database()
            );
        END
        $$;
    """)
    op.execute("GRANT USAGE ON SCHEMA public TO sales_dash_expiry_worker")
    op.execute(
        "GRANT SELECT (id, expiry_warning_days, is_active) "
        "ON companies TO sales_dash_expiry_worker"
    )
    op.execute(
        "GRANT SELECT (company_id, id, name, sku, is_active, track_inventory) "
        "ON products TO sales_dash_expiry_worker"
    )
    op.execute(
        "GRANT SELECT (company_id, id, product_id, batch_code, expiry_date) "
        "ON stock_batches TO sales_dash_expiry_worker"
    )
    op.execute(
        "GRANT SELECT (company_id, product_id, batch_id, movement_type, quantity) "
        "ON stock_movements TO sales_dash_expiry_worker"
    )
    op.execute(
        "GRANT SELECT (company_id, user_id, role, status) "
        "ON company_memberships TO sales_dash_expiry_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON inventory_expiry_alert_states "
        "TO sales_dash_expiry_worker"
    )
    op.execute("GRANT INSERT ON app_notifications TO sales_dash_expiry_worker")


def downgrade():
    op.execute(
        "DROP POLICY IF EXISTS expiry_worker_notification_insert ON app_notifications"
    )
    op.execute(
        "DROP POLICY IF EXISTS expiry_worker_state_tenant_access "
        "ON inventory_expiry_alert_states"
    )
    for table in ("products", "stock_batches", "stock_movements"):
        op.execute(
            f"DROP POLICY IF EXISTS expiry_worker_{table}_tenant_select ON {table}"
        )
    op.execute(
        "DROP POLICY IF EXISTS expiry_worker_company_memberships_tenant_select "
        "ON company_memberships"
    )
    op.execute(
        "DROP POLICY IF EXISTS expiry_worker_company_dispatch ON companies"
    )
    op.execute(
        "ALTER TABLE inventory_expiry_alert_states NO FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE inventory_expiry_alert_states DISABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "REVOKE INSERT ON app_notifications FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE ON inventory_expiry_alert_states "
        "FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT (id, expiry_warning_days, is_active) "
        "ON companies FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT (company_id, id, name, sku, is_active, track_inventory) "
        "ON products FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT (company_id, id, product_id, batch_code, expiry_date) "
        "ON stock_batches FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT (company_id, product_id, batch_id, movement_type, quantity) "
        "ON stock_movements FROM sales_dash_expiry_worker"
    )
    op.execute(
        "REVOKE SELECT (company_id, user_id, role, status) "
        "ON company_memberships FROM sales_dash_expiry_worker"
    )
    op.execute("REVOKE USAGE ON SCHEMA public FROM sales_dash_expiry_worker")
    op.execute("""
        DO $$
        BEGIN
            EXECUTE format(
                'REVOKE CONNECT ON DATABASE %I FROM sales_dash_expiry_worker',
                current_database()
            );
        END
        $$;
    """)
    op.execute("ALTER ROLE sales_dash_expiry_worker NOLOGIN")
    op.drop_constraint(
        "notification_type_is_supported", "app_notifications", type_="check"
    )
    op.create_check_constraint(
        "notification_type_is_supported",
        "app_notifications",
        "notification_type IN ("
        "'discount_approval_requested', 'discount_approval_decided', "
        "'inventory_batch_expiring', 'inventory_batch_expired')",
    )
    op.drop_index(
        "ix_expiry_alert_states_company_state",
        table_name="inventory_expiry_alert_states",
    )
    op.drop_table("inventory_expiry_alert_states")
