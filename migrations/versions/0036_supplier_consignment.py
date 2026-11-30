"""Add supplier consignment agreements and batch-level ownership attribution.

Revision ID: 0036_supplier_consignment
Revises: 0035_supplier_credit_notes
"""

import sqlalchemy as sa
from alembic import op

revision = "0036_supplier_consignment"
down_revision = "0035_supplier_credit_notes"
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
    "'supplier_credit_note_recorded', 'consignment_agreement_created', 'consignment_agreement_closed', 'expense_created', 'expense_voided')"  # noqa: E501
)


PREVIOUS_AUDIT_EVENTS = AUDIT_EVENTS.replace(
    "'consignment_agreement_created', 'consignment_agreement_closed', ", ""
)


def upgrade():
    op.create_table(
        "supplier_consignment_agreements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("supplier_id", sa.Uuid(), nullable=False),
        sa.Column("agreement_reference", sa.String(length=120), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_until", sa.Date(), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("payment_terms", sa.String(length=500), nullable=True),
        sa.Column("notes", sa.String(length=1000), nullable=True),
        sa.Column("status", sa.String(length=12), server_default="active", nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('active', 'closed')", name="consignment_agreement_status_supported"
        ),
        sa.CheckConstraint(
            "length(trim(agreement_reference)) > 0",
            name="consignment_agreement_reference_not_empty",
        ),
        sa.CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="consignment_agreement_currency_iso",
        ),
        sa.CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="consignment_agreement_dates_valid",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_consignment_agreements_supplier_same_company",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_agreements_creator_membership",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id", "id", name="uq_supplier_consignment_agreements_company_id"
        ),
        sa.UniqueConstraint(
            "company_id",
            "supplier_id",
            "agreement_reference",
            name="uq_supplier_consignment_agreement_reference",
        ),
    )
    op.create_index(
        "ix_consignment_agreements_company_supplier_status",
        "supplier_consignment_agreements",
        ["company_id", "supplier_id", "status"],
    )
    op.add_column(
        "stock_batches",
        sa.Column("consignment_agreement_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_stock_batches_consignment_agreement_same_company",
        "stock_batches",
        "supplier_consignment_agreements",
        ["company_id", "consignment_agreement_id"],
        ["company_id", "id"],
        ondelete="NO ACTION",
    )
    op.execute("REVOKE ALL ON supplier_consignment_agreements FROM sales_dash_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON supplier_consignment_agreements TO sales_dash_app")
    op.execute("ALTER TABLE supplier_consignment_agreements ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE supplier_consignment_agreements FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY supplier_consignment_agreements_company_access
        ON supplier_consignment_agreements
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
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", AUDIT_EVENTS)


def downgrade():
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", PREVIOUS_AUDIT_EVENTS)
    op.execute(
        "DROP POLICY IF EXISTS supplier_consignment_agreements_company_access "
        "ON supplier_consignment_agreements"
    )
    op.execute("ALTER TABLE supplier_consignment_agreements NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE supplier_consignment_agreements DISABLE ROW LEVEL SECURITY")
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE ON supplier_consignment_agreements FROM sales_dash_app"
    )
    op.drop_constraint(
        "fk_stock_batches_consignment_agreement_same_company",
        "stock_batches",
        type_="foreignkey",
    )
    op.drop_column("stock_batches", "consignment_agreement_id")
    op.drop_index(
        "ix_consignment_agreements_company_supplier_status",
        table_name="supplier_consignment_agreements",
    )
    op.drop_table("supplier_consignment_agreements")
