"""Record actual supplier payments and allocations to payable sources.

Revision ID: 0040_supplier_payments
Revises: 0039_supplier_payouts
"""

import sqlalchemy as sa
from alembic import op

revision = "0040_supplier_payments"
down_revision = "0039_supplier_payouts"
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
    "'purchase_order_receipt_recorded','supplier_invoice_recorded','supplier_invoice_matched','supplier_credit_note_recorded','expense_created','expense_voided','supplier_payment_recorded')"
)

PREVIOUS_EVENTS = EVENTS.replace(",'supplier_payment_recorded'", "")


def _tenant_table(name, columns, constraints):
    op.create_table(
        name,
        *columns,
        *constraints,
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "id", name=f"uq_{name}_company_id"),
    )
    op.execute(f"REVOKE ALL ON {name} FROM sales_dash_app")
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY {name}_company_access ON {name}
        FOR ALL TO sales_dash_app
        USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
        WITH CHECK (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    """)
    op.execute(f"GRANT SELECT, INSERT ON {name} TO sales_dash_app")


def upgrade():
    _tenant_table(
        "supplier_payments",
        [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("company_id", sa.Uuid(), nullable=False),
            sa.Column("supplier_id", sa.Uuid(), nullable=False),
            sa.Column("payment_reference", sa.String(120), nullable=False),
            sa.Column("payment_date", sa.Date(), nullable=False),
            sa.Column("payment_method", sa.String(40), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("evidence_reference", sa.String(500)),
            sa.Column("notes", sa.String(1000)),
            sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        ],
        [
            sa.UniqueConstraint(
                "company_id",
                "supplier_id",
                "payment_reference",
                name="uq_supplier_payment_reference",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"],
                ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_payments_supplier_same_company",
                ondelete="NO ACTION",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "created_by_user_id"],
                ["company_memberships.company_id", "company_memberships.user_id"],
                name="fk_supplier_payments_creator_membership",
                ondelete="NO ACTION",
            ),
            sa.CheckConstraint("amount > 0", name="supplier_payment_amount_positive"),
            sa.CheckConstraint(
                "length(trim(payment_reference)) > 0",
                name="supplier_payment_reference_not_empty",
            ),
            sa.CheckConstraint(
                "length(trim(payment_method)) > 0",
                name="supplier_payment_method_not_empty",
            ),
            sa.CheckConstraint(
                "currency = upper(currency) AND length(currency) = 3",
                name="supplier_payment_currency_iso",
            ),
        ],
    )
    op.create_index(
        "ix_supplier_payments_company_supplier_date",
        "supplier_payments",
        ["company_id", "supplier_id", "payment_date"],
    )

    _tenant_table(
        "supplier_payment_allocations",
        [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("company_id", sa.Uuid(), nullable=False),
            sa.Column("payment_id", sa.Uuid(), nullable=False),
            sa.Column("invoice_id", sa.Uuid()),
            sa.Column("statement_id", sa.Uuid()),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        ],
        [
            sa.UniqueConstraint(
                "company_id",
                "payment_id",
                "invoice_id",
                name="uq_supplier_payment_allocation_invoice",
            ),
            sa.UniqueConstraint(
                "company_id",
                "payment_id",
                "statement_id",
                name="uq_supplier_payment_allocation_statement",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "payment_id"],
                ["supplier_payments.company_id", "supplier_payments.id"],
                name="fk_supplier_payment_allocations_payment",
                ondelete="NO ACTION",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "invoice_id"],
                ["supplier_invoices.company_id", "supplier_invoices.id"],
                name="fk_supplier_payment_allocations_invoice",
                ondelete="NO ACTION",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "statement_id"],
                [
                    "consignment_settlement_statements.company_id",
                    "consignment_settlement_statements.id",
                ],
                name="fk_supplier_payment_allocations_statement",
                ondelete="NO ACTION",
            ),
            sa.CheckConstraint("amount > 0", name="supplier_payment_allocation_positive"),
            sa.CheckConstraint(
                "(invoice_id IS NOT NULL AND statement_id IS NULL) OR "
                "(invoice_id IS NULL AND statement_id IS NOT NULL)",
                name="supplier_payment_allocation_one_source",
            ),
        ],
    )
    op.create_index(
        "ix_supplier_payment_allocations_company_invoice",
        "supplier_payment_allocations",
        ["company_id", "invoice_id"],
    )
    op.create_index(
        "ix_supplier_payment_allocations_company_statement",
        "supplier_payment_allocations",
        ["company_id", "statement_id"],
    )
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", EVENTS)


def downgrade():
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", PREVIOUS_EVENTS)
    for name in ("supplier_payment_allocations", "supplier_payments"):
        op.execute(f"DROP POLICY IF EXISTS {name}_company_access ON {name}")
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {name} FROM sales_dash_app")
    op.drop_index(
        "ix_supplier_payment_allocations_company_statement",
        table_name="supplier_payment_allocations",
    )
    op.drop_index(
        "ix_supplier_payment_allocations_company_invoice",
        table_name="supplier_payment_allocations",
    )
    op.drop_table("supplier_payment_allocations")
    op.drop_index(
        "ix_supplier_payments_company_supplier_date",
        table_name="supplier_payments",
    )
    op.drop_table("supplier_payments")
