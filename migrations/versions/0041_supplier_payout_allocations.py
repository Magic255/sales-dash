"""Reserve payable balances for pending supplier payout instructions.

Revision ID: 0041_supplier_payout_allocations
Revises: 0040_supplier_payments
"""

import sqlalchemy as sa
from alembic import op

revision = "0041_supplier_payout_allocations"
down_revision = "0040_supplier_payments"
branch_labels = None
depends_on = None

EVENTS = (
    "event_type IN ('login_succeeded','password_changed','company_selected','logout','email_verified','password_reset',"  # noqa: E501
    "'company_invitation_created','company_invitation_accepted','company_invitation_revoked','mfa_enabled','mfa_disabled','mfa_recovery_code_used',"
    "'company_settings_updated','team_member_role_changed','team_member_suspended','team_member_reactivated','product_created','product_updated',"
    "'discount_limits_updated','discount_approval_requested','discount_approval_decided','price_floor_override','discount_applied',"
    "'product_compliance_verified','product_compliance_rejected','product_compliance_recalled','product_compliance_exception','product_compliance_policy_updated',"
    "'product_compliance_not_required_release','product_compliance_evidence_uploaded','product_compliance_evidence_downloaded','supplier_created',"
    "'supplier_approved','supplier_restricted','supplier_suspended','supplier_rejected','supplier_re_review_required','supplier_document_uploaded',"
    "'supplier_document_rejected','supplier_document_downloaded','purchase_order_created','consignment_agreement_created','consignment_agreement_closed',"
    "'consignment_settlement_statement_created','consignment_settlement_statement_approved','consignment_supplier_payment_recorded',"
    "'supplier_beneficiary_created','supplier_beneficiary_verified','supplier_payout_requested','supplier_payout_approved','supplier_payout_simulated',"
    "'purchase_order_receipt_recorded','supplier_invoice_recorded','supplier_invoice_matched','supplier_credit_note_recorded','expense_created','expense_voided','supplier_payment_recorded','supplier_payout_cancelled')"
)
PREVIOUS_EVENTS = EVENTS.replace(",'supplier_payout_cancelled'", "")


def upgrade():
    op.create_table(
        "supplier_payout_allocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("payout_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid()),
        sa.Column("statement_id", sa.Uuid()),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "payout_id"],
            ["supplier_payout_instructions.company_id", "supplier_payout_instructions.id"],
            name="fk_supplier_payout_allocations_payout",
            ondelete="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "invoice_id"],
            ["supplier_invoices.company_id", "supplier_invoices.id"],
            name="fk_supplier_payout_allocations_invoice",
            ondelete="NO ACTION",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            name="fk_supplier_payout_allocations_statement",
            ondelete="NO ACTION",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id",
            "id",
            name="uq_supplier_payout_allocations_company_id",
        ),
        sa.UniqueConstraint(
            "company_id",
            "payout_id",
            "invoice_id",
            name="uq_supplier_payout_allocation_invoice",
        ),
        sa.UniqueConstraint(
            "company_id",
            "payout_id",
            "statement_id",
            name="uq_supplier_payout_allocation_statement",
        ),
        sa.CheckConstraint("amount > 0", name="supplier_payout_allocation_positive"),
        sa.CheckConstraint(
            "(invoice_id IS NOT NULL AND statement_id IS NULL) OR "
            "(invoice_id IS NULL AND statement_id IS NOT NULL)",
            name="supplier_payout_allocation_one_source",
        ),
    )
    op.execute("REVOKE ALL ON supplier_payout_allocations FROM sales_dash_app")
    op.execute("ALTER TABLE supplier_payout_allocations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE supplier_payout_allocations FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY supplier_payout_allocations_company_access
        ON supplier_payout_allocations FOR ALL TO sales_dash_app
        USING (
            company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
        )
        WITH CHECK (
            company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
        )
    """)
    op.execute("GRANT SELECT, INSERT ON supplier_payout_allocations TO sales_dash_app")
    op.create_index(
        "ix_supplier_payout_allocations_company_invoice",
        "supplier_payout_allocations",
        ["company_id", "invoice_id"],
    )
    op.create_index(
        "ix_supplier_payout_allocations_company_statement",
        "supplier_payout_allocations",
        ["company_id", "statement_id"],
    )
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", EVENTS)


def downgrade():
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", PREVIOUS_EVENTS)
    op.execute(
        "DROP POLICY IF EXISTS supplier_payout_allocations_company_access "
        "ON supplier_payout_allocations"
    )
    op.execute("ALTER TABLE supplier_payout_allocations NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE supplier_payout_allocations DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON supplier_payout_allocations FROM sales_dash_app")
    op.drop_index(
        "ix_supplier_payout_allocations_company_statement",
        table_name="supplier_payout_allocations",
    )
    op.drop_index(
        "ix_supplier_payout_allocations_company_invoice",
        table_name="supplier_payout_allocations",
    )
    op.drop_table("supplier_payout_allocations")
