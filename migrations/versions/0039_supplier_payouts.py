"""Supplier beneficiary profiles and maker-checker simulated payouts.

Revision ID: 0039_supplier_payouts
Revises: 0038_consignment_payments
"""

import sqlalchemy as sa
from alembic import op

revision = "0039_supplier_payouts"
down_revision = "0038_consignment_payments"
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
    "'purchase_order_receipt_recorded','supplier_invoice_recorded','supplier_invoice_matched','supplier_credit_note_recorded','expense_created','expense_voided')"
)

PREVIOUS_EVENTS = (
    EVENTS.replace(",'supplier_beneficiary_created'", "")
    .replace(",'supplier_beneficiary_verified'", "")
    .replace(",'supplier_payout_requested'", "")
    .replace(",'supplier_payout_approved'", "")
    .replace(",'supplier_payout_simulated'", "")
)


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
    op.execute(f"""CREATE POLICY {name}_company_access ON {name} FOR ALL TO sales_dash_app
      USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
      WITH CHECK (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)""")  # noqa: E501
    op.execute(f"GRANT SELECT, INSERT ON {name} TO sales_dash_app")


def upgrade():
    _tenant_table(
        "supplier_beneficiaries",
        [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("company_id", sa.Uuid(), nullable=False),
            sa.Column("supplier_id", sa.Uuid(), nullable=False),
            sa.Column("channel", sa.String(24), nullable=False),
            sa.Column("provider_name", sa.String(80), nullable=False),
            sa.Column("beneficiary_name", sa.String(160), nullable=False),
            sa.Column("destination_masked", sa.String(160), nullable=False),
            sa.Column("destination_token", sa.String(255)),
            sa.Column("currency", sa.String(3), server_default="TZS", nullable=False),
            sa.Column(
                "status", sa.String(24), server_default="pending_verification", nullable=False
            ),
            sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
            sa.Column("verified_by_user_id", sa.Uuid()),
            sa.Column("verified_at", sa.DateTime(timezone=True)),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        ],
        [
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"],
                ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_beneficiaries_supplier",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "created_by_user_id"],
                ["company_memberships.company_id", "company_memberships.user_id"],
                name="fk_supplier_beneficiaries_creator",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "verified_by_user_id"],
                ["company_memberships.company_id", "company_memberships.user_id"],
                name="fk_supplier_beneficiaries_verifier",
            ),
            sa.CheckConstraint(
                "channel IN ('bank_transfer','mobile_money')", name="supplier_beneficiary_channel"
            ),
            sa.CheckConstraint(
                "status IN ('pending_verification','verified','inactive')",
                name="supplier_beneficiary_status",
            ),
            sa.CheckConstraint(
                "verified_by_user_id IS NULL OR verified_by_user_id <> created_by_user_id",
                name="supplier_beneficiary_no_self_verify",
            ),
            sa.CheckConstraint(
                "currency = upper(currency) AND length(currency)=3",
                name="supplier_beneficiary_currency",
            ),
        ],
    )
    op.create_index(
        "ix_supplier_beneficiaries_company_supplier",
        "supplier_beneficiaries",
        ["company_id", "supplier_id"],
    )
    _tenant_table(
        "supplier_payout_instructions",
        [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("company_id", sa.Uuid(), nullable=False),
            sa.Column("supplier_id", sa.Uuid(), nullable=False),
            sa.Column("beneficiary_id", sa.Uuid(), nullable=False),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("purpose_reference", sa.String(160), nullable=False),
            sa.Column("idempotency_key", sa.String(120), nullable=False),
            sa.Column("status", sa.String(24), server_default="pending_approval", nullable=False),
            sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
            sa.Column("approved_by_user_id", sa.Uuid()),
            sa.Column("approved_at", sa.DateTime(timezone=True)),
            sa.Column("provider_transaction_id", sa.String(160)),
            sa.Column("simulated", sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        ],
        [
            sa.UniqueConstraint(
                "company_id", "idempotency_key", name="uq_supplier_payout_idempotency"
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "supplier_id"],
                ["suppliers.company_id", "suppliers.id"],
                name="fk_supplier_payouts_supplier",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "beneficiary_id"],
                ["supplier_beneficiaries.company_id", "supplier_beneficiaries.id"],
                name="fk_supplier_payouts_beneficiary",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "created_by_user_id"],
                ["company_memberships.company_id", "company_memberships.user_id"],
                name="fk_supplier_payouts_creator",
            ),
            sa.ForeignKeyConstraint(
                ["company_id", "approved_by_user_id"],
                ["company_memberships.company_id", "company_memberships.user_id"],
                name="fk_supplier_payouts_approver",
            ),
            sa.CheckConstraint("amount > 0", name="supplier_payout_amount_positive"),
            sa.CheckConstraint(
                "currency = upper(currency) AND length(currency)=3", name="supplier_payout_currency"
            ),
            sa.CheckConstraint(
                "status IN ('pending_approval','approved','simulated_success','cancelled')",
                name="supplier_payout_status",
            ),
            sa.CheckConstraint(
                "approved_by_user_id IS NULL OR approved_by_user_id <> created_by_user_id",
                name="supplier_payout_no_self_approval",
            ),
            sa.CheckConstraint(
                "(status IN ('pending_approval','cancelled') AND approved_by_user_id IS NULL) OR (status IN ('approved','simulated_success') AND approved_by_user_id IS NOT NULL)",  # noqa: E501
                name="supplier_payout_approval_consistent",
            ),
        ],
    )
    op.execute(
        "GRANT UPDATE (status, verified_by_user_id, verified_at) ON supplier_beneficiaries TO sales_dash_app"  # noqa: E501
    )
    op.execute(
        "GRANT UPDATE (status, approved_by_user_id, approved_at, provider_transaction_id, simulated) ON supplier_payout_instructions TO sales_dash_app"  # noqa: E501
    )
    op.create_index(
        "ix_supplier_payouts_company_supplier_date",
        "supplier_payout_instructions",
        ["company_id", "supplier_id", "created_at"],
    )
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint("event_type_is_supported", "audit_logs", EVENTS)


def downgrade():
    op.drop_constraint("event_type_is_supported", "audit_logs", type_="check")
    op.create_check_constraint(
        "event_type_is_supported", "audit_logs", PREVIOUS_EVENTS
    )
    for name in ("supplier_payout_instructions", "supplier_beneficiaries"):
        op.execute(f"DROP POLICY IF EXISTS {name}_company_access ON {name}")
        op.execute(f"ALTER TABLE {name} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {name} FROM sales_dash_app")
    op.drop_index(
        "ix_supplier_payouts_company_supplier_date", table_name="supplier_payout_instructions"
    )
    op.drop_table("supplier_payout_instructions")
    op.drop_index("ix_supplier_beneficiaries_company_supplier", table_name="supplier_beneficiaries")
    op.drop_table("supplier_beneficiaries")
