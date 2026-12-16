"""Add reviewable consignment settlement statements.

Revision ID: 0037_consignment_settlements
Revises: 0036_supplier_consignment
"""

import sqlalchemy as sa
from alembic import op

revision = "0037_consignment_settlements"
down_revision = "0036_supplier_consignment"
branch_labels = None
depends_on = None


AUDIT_EVENTS = (
    "event_type IN ('login_succeeded', 'password_changed', 'company_selected', 'logout', "
    "'email_verified', 'password_reset', 'company_invitation_created', "
    "'company_invitation_accepted', 'company_invitation_revoked', 'mfa_enabled', "
    "'mfa_disabled', 'mfa_recovery_code_used', 'company_settings_updated', "
    "'team_member_role_changed', 'team_member_suspended', 'team_member_reactivated', "
    "'product_created', 'product_updated', 'discount_limits_updated', "
    "'discount_approval_requested', 'discount_approval_decided', 'price_floor_override', "
    "'discount_applied', 'product_compliance_verified', 'product_compliance_rejected', "
    "'product_compliance_recalled', 'product_compliance_exception', "
    "'product_compliance_policy_updated', 'product_compliance_not_required_release', "
    "'product_compliance_evidence_uploaded', 'product_compliance_evidence_downloaded', "
    "'supplier_created', 'supplier_approved', 'supplier_restricted', 'supplier_suspended', "
    "'supplier_rejected', 'supplier_re_review_required', 'supplier_document_uploaded', "
    "'supplier_document_rejected', 'supplier_document_downloaded', 'purchase_order_created', "
    "'purchase_order_receipt_recorded', 'supplier_invoice_recorded', 'supplier_invoice_matched', "
    "'supplier_credit_note_recorded', 'consignment_agreement_created', 'consignment_agreement_closed', 'consignment_settlement_statement_created', 'consignment_settlement_statement_approved', 'expense_created', 'expense_voided')"  # noqa: E501
)


PREVIOUS_AUDIT_EVENTS = AUDIT_EVENTS.replace(
    "'consignment_settlement_statement_created', 'consignment_settlement_statement_approved', ", ""
)


def upgrade():
    op.create_table(
        "consignment_settlement_statements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("agreement_id", sa.Uuid(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=12), server_default="draft", nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), server_default="0", nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'approved')", name="consignment_settlement_status_supported"
        ),
        sa.CheckConstraint(
            "period_end >= period_start", name="consignment_settlement_period_valid"
        ),
        sa.CheckConstraint(
            "(status = 'draft' AND approved_by_user_id IS NULL AND approved_at IS NULL) "
            "OR (status = 'approved' AND approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)",  # noqa: E501
            name="consignment_settlement_approval_consistent",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "agreement_id"],
            ["supplier_consignment_agreements.company_id", "supplier_consignment_agreements.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_agreement_same_company",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_creator_membership",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "approved_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_approver_membership",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "id", name="uq_consignment_settlements_company_id"),
        sa.UniqueConstraint(
            "company_id",
            "agreement_id",
            "period_start",
            "period_end",
            name="uq_consignment_settlement_period",
        ),
    )
    op.create_index(
        "ix_consignment_settlements_company_agreement",
        "consignment_settlement_statements",
        ["company_id", "agreement_id", "period_start"],
    )
    op.create_table(
        "consignment_settlement_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("sold_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("voided_quantity", sa.Numeric(12, 3), server_default="0", nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 2), nullable=False),
        sa.CheckConstraint(
            "sold_quantity >= 0 AND voided_quantity >= 0",
            name="consignment_settlement_quantities_nonnegative",
        ),
        sa.CheckConstraint(
            "unit_cost >= 0",
            name="consignment_settlement_unit_cost_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_statement",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_batch",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_product",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id",
            "statement_id",
            "batch_id",
            name="uq_consignment_settlement_line_batch",
        ),
    )
    op.create_index(
        "ix_consignment_settlement_lines_company_statement",
        "consignment_settlement_lines",
        ["company_id", "statement_id"],
    )

    for table in ("consignment_settlement_statements", "consignment_settlement_lines"):
        op.execute(f"REVOKE ALL ON {table} FROM sales_dash_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY {table}_company_access
            ON {table}
            FOR ALL TO sales_dash_app
            USING (
                company_id =
                    NULLIF(current_setting('app.current_company_id', true), '')::uuid
            )
            WITH CHECK (
                company_id =
                    NULLIF(current_setting('app.current_company_id', true), '')::uuid
            )
        """)
    op.execute("GRANT SELECT, INSERT ON consignment_settlement_statements TO sales_dash_app")
    op.execute(
        "GRANT UPDATE (status, approved_by_user_id, approved_at) "
        "ON consignment_settlement_statements TO sales_dash_app"
    )
    op.execute("GRANT SELECT, INSERT ON consignment_settlement_lines TO sales_dash_app")
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", AUDIT_EVENTS)


def downgrade():
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", PREVIOUS_AUDIT_EVENTS)
    for table in ("consignment_settlement_lines", "consignment_settlement_statements"):
        op.execute(f"DROP POLICY IF EXISTS {table}_company_access ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM sales_dash_app")
    op.drop_index(
        "ix_consignment_settlement_lines_company_statement",
        table_name="consignment_settlement_lines",
    )
    op.drop_table("consignment_settlement_lines")
    op.drop_index(
        "ix_consignment_settlements_company_agreement",
        table_name="consignment_settlement_statements",
    )
    op.drop_table("consignment_settlement_statements")
