"""Core identity and multi-company membership models."""

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from ..company_invitation import CompanyInvitation  # noqa: F401
from ..email_verification import EmailVerificationToken  # noqa: F401
from ..extensions import db
from ..mfa_models import MfaCredential, MfaRecoveryCode  # noqa: F401
from ..password_reset import PasswordResetToken  # noqa: F401
from .sales_target import SalesTarget  # noqa: F401 - register monthly target model


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class User(db.Model):
    """A global account that can belong to multiple companies."""

    __tablename__ = "users"
    __table_args__ = (
        db.UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint(
            "length(email) > 0 AND email = lower(trim(email))",
            name="email_normalized",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(120))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default="true")
    email_verified: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    auth_version: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )

    @validates("email")
    def normalize_email(self, _key: str, value: str) -> str:
        return value.strip().lower()

    memberships: Mapped[list["CompanyMembership"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Company(db.Model):
    """A tenant workspace with its own company-specific data."""

    __tablename__ = "companies"
    __table_args__ = (
        db.UniqueConstraint("slug", name="uq_companies_slug"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_empty"),
        CheckConstraint("length(slug) > 0", name="slug_not_empty"),
        CheckConstraint("slug = lower(trim(slug))", name="slug_normalized"),
        CheckConstraint(
            "salesperson_discount_limit >= 0 AND salesperson_discount_limit <= 100",
            name="salesperson_discount_limit_range",
        ),
        CheckConstraint(
            "manager_discount_limit >= 0 AND manager_discount_limit <= 100",
            name="manager_discount_limit_range",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    salesperson_discount_limit: Mapped[Decimal] = mapped_column(
        db.Numeric(5, 2),
        nullable=False,
        default=Decimal("5.00"),
        server_default="5.00",
    )
    manager_discount_limit: Mapped[Decimal] = mapped_column(
        db.Numeric(5, 2),
        nullable=False,
        default=Decimal("15.00"),
        server_default="15.00",
    )
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )

    @validates("slug")
    def normalize_slug(self, _key: str, value: str) -> str:
        return value.strip().lower()

    memberships: Mapped[list["CompanyMembership"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )


class CompanyMembership(db.Model):
    """A user's membership and role inside one company."""

    __tablename__ = "company_memberships"
    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'manager', 'salesperson', 'viewer')",
            name="role_is_supported",
        ),
        CheckConstraint(
            "status IN ('active', 'invited', 'suspended')",
            name="status_is_supported",
        ),
        db.Index("ix_company_memberships_user_id", "user_id"),
    )

    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, default="viewer", server_default="viewer"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    company: Mapped[Company] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class AuditLog(db.Model):
    """Minimal security events, scoped by company and never edited by the app."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        db.CheckConstraint(
            "event_type IN ('login_succeeded', 'password_changed', "
            "'company_selected', 'logout', 'email_verified', 'password_reset', "
            "'company_invitation_created', 'company_invitation_accepted', "
            "'company_invitation_revoked', 'mfa_enabled', 'mfa_disabled', "
            "'mfa_recovery_code_used', 'company_settings_updated', "
            "'team_member_role_changed', 'team_member_suspended', "
            "'team_member_reactivated', 'product_created', 'product_updated', "
            "'discount_limits_updated', 'discount_approval_requested', "
            "'discount_approval_decided', 'price_floor_override', 'discount_applied', "
            "'product_compliance_verified', 'product_compliance_rejected', "
            "'product_compliance_recalled', 'product_compliance_exception', "
            "'product_compliance_policy_updated', 'product_compliance_not_required_release', "
            "'product_compliance_evidence_uploaded', "
            "'product_compliance_evidence_downloaded', 'supplier_created', 'supplier_beneficiary_created', 'supplier_beneficiary_verified', "  # noqa: E501
            "'supplier_payout_requested', 'supplier_payout_approved', 'supplier_payout_simulated', 'supplier_payout_cancelled', 'supplier_approved', 'supplier_restricted', 'supplier_suspended', "  # noqa: E501
            "'supplier_rejected', 'supplier_re_review_required', "
            "'supplier_document_uploaded', 'supplier_document_rejected', "
            "'supplier_document_downloaded', 'purchase_order_created', 'consignment_agreement_created', "  # noqa: E501
            "'consignment_agreement_closed', 'consignment_settlement_statement_created', 'consignment_settlement_statement_approved', 'consignment_supplier_payment_recorded', 'purchase_order_receipt_recorded', 'supplier_invoice_recorded', 'supplier_invoice_matched', 'supplier_credit_note_recorded', 'supplier_payment_recorded', 'expense_created', 'expense_voided')",  # noqa: E501
            name="event_type_is_supported",
        ),
        db.Index(
            "ix_audit_logs_company_time",
            "company_id",
            "occurred_at"),
        db.Index(
            "ix_audit_logs_actor_time",
            "actor_user_id",
            "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    company_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict | None] = mapped_column(db.JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Customer(db.Model):
    """A customer record owned by exactly one company."""

    __tablename__ = "customers"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_customers_company_id_id"),
        db.UniqueConstraint("company_id", "email", name="uq_customers_company_email"),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_customers_creator_membership",
        ),
        CheckConstraint("length(trim(name)) > 0", name="name_not_empty"),
        CheckConstraint(
            "email IS NULL OR email = lower(trim(email))",
            name="email_normalized",
        ),
        db.Index("ix_customers_company_name", "company_id", "name"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(40))
    organization: Mapped[str | None] = mapped_column(String(160))
    notes: Mapped[str | None] = mapped_column(String(2000))
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default="true")
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )


class Expense(db.Model):
    """Append-only company expense record; voiding preserves the original entry."""

    __tablename__ = "expenses"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_expenses_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_expenses_creator_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "voided_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_expenses_voider_membership",
        ),
        CheckConstraint("amount > 0", name="expense_amount_positive"),
        CheckConstraint("length(trim(description)) > 0", name="expense_description_not_empty"),
        CheckConstraint("length(trim(category)) > 0", name="expense_category_not_empty"),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3",
            name="expense_currency_iso",
        ),
        CheckConstraint("status IN ('recorded', 'void')", name="expense_status_supported"),
        CheckConstraint(
            "(status = 'recorded' AND void_reason IS NULL AND voided_by_user_id IS NULL "
            "AND voided_at IS NULL) OR (status = 'void' AND length(trim(void_reason)) > 0 "
            "AND voided_by_user_id IS NOT NULL AND voided_at IS NOT NULL)",
            name="expense_void_fields_consistent",
        ),
        db.Index("ix_expenses_company_date", "company_id", "expense_date"),
        db.Index("ix_expenses_company_category", "company_id", "category"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    category: Mapped[str] = mapped_column(String(60), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="TZS", server_default="TZS"
    )
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method: Mapped[str | None] = mapped_column(String(40))
    reference: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default="recorded", server_default="recorded"
    )
    void_reason: Mapped[str | None] = mapped_column(String(500))
    voided_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Product(db.Model):
    """A company-owned product or service offered for sale."""

    __tablename__ = "products"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_products_company_id_id"),
        db.UniqueConstraint("company_id", "sku", name="uq_products_company_sku"),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_products_creator_membership",
        ),
        CheckConstraint("length(trim(name)) > 0", name="name_not_empty"),
        CheckConstraint("length(trim(sku)) > 0", name="sku_not_empty"),
        CheckConstraint("unit_price >= 0", name="unit_price_nonnegative"),
        CheckConstraint("cost_price >= 0", name="cost_price_nonnegative"),
        CheckConstraint("minimum_selling_price >= cost_price", name="minimum_price_covers_cost"),
        CheckConstraint("unit_price >= minimum_selling_price", name="unit_price_covers_floor"),
        CheckConstraint("low_stock_threshold >= 0", name="low_stock_threshold_nonnegative"),
        CheckConstraint(
            "category_key = lower(trim(category_key)) AND length(category_key) > 0",
            name="category_key_normalized",
        ),
        CheckConstraint(
            "market_country IS NULL OR "
            "(market_country = upper(market_country) AND length(market_country) = 2)",
            name="market_country_iso_code",
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3",
            name="currency_iso_code",
        ),
        db.Index("ix_products_company_name", "company_id", "name"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(String(2000))
    unit_price: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)
    cost_price: Mapped[Decimal] = mapped_column(
        db.Numeric(12, 2), nullable=False, default=0, server_default="0"
    )
    minimum_selling_price: Mapped[Decimal] = mapped_column(
        db.Numeric(12, 2), nullable=False, default=0, server_default="0"
    )
    track_inventory: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    compliance_required: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    category_key: Mapped[str] = mapped_column(
        String(80), nullable=False, default="general", server_default="general"
    )
    market_country: Mapped[str | None] = mapped_column(String(2))
    low_stock_threshold: Mapped[Decimal] = mapped_column(
        db.Numeric(12, 3), nullable=False, default=0, server_default="0"
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="TZS", server_default="TZS"
    )
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default="true")
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )


class CategoryCompliancePolicy(db.Model):
    """Company-specific compliance rules for a product category and market."""

    __tablename__ = "category_compliance_policies"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "category_key",
            "market_country",
            name="uq_compliance_policy_company_category_country",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "updated_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_compliance_policy_updater_membership",
        ),
        CheckConstraint(
            "approval_mode IN ('required', 'admin_exception', 'not_required')",
            name="approval_mode_supported",
        ),
        CheckConstraint(
            "NOT legal_requirement OR approval_mode = 'required'",
            name="legal_requirement_no_exception",
        ),
        CheckConstraint(
            "requirement_source_url IS NULL OR requirement_source_url LIKE 'https://%'",
            name="requirement_source_https",
        ),
        CheckConstraint(
            "category_key = lower(trim(category_key)) AND length(category_key) > 0",
            name="category_key_normalized",
        ),
        CheckConstraint(
            "market_country = upper(market_country) AND length(market_country) = 2",
            name="market_country_iso_code",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    category_key: Mapped[str] = mapped_column(String(80), nullable=False)
    market_country: Mapped[str] = mapped_column(String(2), nullable=False)
    approval_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    legal_requirement: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    requirement_source_url: Mapped[str | None] = mapped_column(String(500))
    requirement_reference: Mapped[str | None] = mapped_column(String(200))
    accepted_authorities: Mapped[list] = mapped_column(db.JSON, nullable=False, default=list)
    updated_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )


class SupplierDocument(db.Model):
    """Encrypted, malware-scanned supplier licence and business evidence."""

    __tablename__ = "supplier_documents"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_documents_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_documents_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "uploaded_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_documents_uploader_membership",
        ),
        CheckConstraint(
            "content_type IN ('application/pdf', 'image/jpeg', 'image/png', 'image/webp')",
            name="supplier_document_content_type_supported",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 8388608",
            name="supplier_document_size_supported",
        ),
        CheckConstraint("length(sha256) = 64", name="supplier_document_sha256_length"),
        CheckConstraint("scan_status = 'clean'", name="supplier_document_must_be_clean"),
        db.Index(
            "ix_supplier_documents_company_supplier",
            "company_id",
            "supplier_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    uploaded_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(180), nullable=False)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    encrypted_content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    scan_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="clean", server_default="clean"
    )
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierConsignmentAgreement(db.Model):
    """Company-scoped agreement defining supplier ownership of received stock."""

    __tablename__ = "supplier_consignment_agreements"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id", "id", name="uq_supplier_consignment_agreements_company_id"
        ),
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "agreement_reference",
            name="uq_supplier_consignment_agreement_reference",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_consignment_agreements_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_agreements_creator_membership",
        ),
        CheckConstraint(
            "status IN ('active', 'closed')",
            name="consignment_agreement_status_supported",
        ),
        CheckConstraint(
            "length(trim(agreement_reference)) > 0",
            name="consignment_agreement_reference_not_empty",
        ),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="consignment_agreement_currency_iso",
        ),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="consignment_agreement_dates_valid",
        ),
        db.Index(
            "ix_consignment_agreements_company_supplier_status",
            "company_id",
            "supplier_id",
            "status",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    agreement_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_until: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    payment_terms: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default="active", server_default="active"
    )
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ConsignmentSettlementStatement(db.Model):
    """Immutable period snapshot of supplier-owned stock sold and owed."""

    __tablename__ = "consignment_settlement_statements"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_consignment_settlements_company_id"),
        db.UniqueConstraint(
            "company_id",
            "agreement_id",
            "period_start",
            "period_end",
            name="uq_consignment_settlement_period",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "agreement_id"],
            ["supplier_consignment_agreements.company_id", "supplier_consignment_agreements.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_agreement_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_creator_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "approved_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlements_approver_membership",
        ),
        CheckConstraint(
            "status IN ('draft', 'approved')", name="consignment_settlement_status_supported"
        ),
        CheckConstraint("period_end >= period_start", name="consignment_settlement_period_valid"),
        CheckConstraint(
            "(status = 'draft' AND approved_by_user_id IS NULL AND approved_at IS NULL) "
            "OR (status = 'approved' AND approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)",  # noqa: E501
            name="consignment_settlement_approval_consistent",
        ),
        db.Index(
            "ix_consignment_settlements_company_agreement",
            "company_id",
            "agreement_id",
            "period_start",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    agreement_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default="draft", server_default="draft"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    approved_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConsignmentSettlementLine(db.Model):
    """Batch-level quantities and agreed cost captured by a settlement snapshot."""

    __tablename__ = "consignment_settlement_lines"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "statement_id",
            "batch_id",
            name="uq_consignment_settlement_line_batch",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_statement",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_batch",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_consignment_settlement_lines_product",
        ),
        CheckConstraint(
            "sold_quantity >= 0 AND voided_quantity >= 0",
            name="consignment_settlement_quantities_nonnegative",
        ),
        CheckConstraint("unit_cost >= 0", name="consignment_settlement_unit_cost_nonnegative"),
        db.Index("ix_consignment_settlement_lines_company_statement", "company_id", "statement_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    statement_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sold_quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    voided_quantity: Mapped[Decimal] = mapped_column(
        db.Numeric(12, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)


class PurchaseOrder(db.Model):
    """Company-scoped purchase order issued to an approved supplier."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_purchase_orders_company_id"),
        db.UniqueConstraint("company_id", "order_number", name="uq_purchase_orders_number"),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_purchase_orders_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_purchase_orders_creator_membership",
        ),
        CheckConstraint(
            "status IN ('issued', 'partially_received', 'received', 'cancelled')",
            name="purchase_order_status_supported",
        ),
        CheckConstraint("length(trim(order_number)) > 0", name="purchase_order_number_not_empty"),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="purchase_order_currency_iso",
        ),
        db.Index(
            "ix_purchase_orders_company_supplier_status", "company_id", "supplier_id", "status"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    order_number: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="issued", server_default="issued"
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000))
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PurchaseOrderLine(db.Model):
    """Ordered product quantity and cumulative accepted quantity."""

    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_purchase_order_lines_company_id"),
        db.UniqueConstraint(
            "company_id", "purchase_order_id", "product_id", name="uq_purchase_order_line_product"
        ),
        db.ForeignKeyConstraint(
            ["company_id", "purchase_order_id"],
            ["purchase_orders.company_id", "purchase_orders.id"],
            ondelete="NO ACTION",
            name="fk_purchase_order_lines_order_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_purchase_order_lines_product_same_company",
        ),
        CheckConstraint("ordered_quantity > 0", name="purchase_order_ordered_qty_positive"),
        CheckConstraint(
            "received_quantity >= 0 AND received_quantity <= ordered_quantity",
            name="purchase_order_received_qty_in_range",
        ),
        CheckConstraint("unit_cost >= 0", name="purchase_order_unit_cost_nonnegative"),
        db.Index("ix_purchase_order_lines_company_order", "company_id", "purchase_order_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    ordered_quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    received_quantity: Mapped[Decimal] = mapped_column(
        db.Numeric(12, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)


class PurchaseOrderReceipt(db.Model):
    """One partial or complete delivery against a purchase order."""

    __tablename__ = "purchase_order_receipts"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_purchase_order_receipts_company_id"),
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "delivery_note_reference",
            name="uq_purchase_receipt_delivery_note",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "purchase_order_id"],
            ["purchase_orders.company_id", "purchase_orders.id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipts_order_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipts_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "received_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipts_receiver_membership",
        ),
        CheckConstraint(
            "length(trim(delivery_note_reference)) > 0",
            name="purchase_receipt_delivery_note_not_empty",
        ),
        db.Index(
            "ix_purchase_receipts_company_order", "company_id", "purchase_order_id", "received_at"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    delivery_note_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    supplier_invoice_reference: Mapped[str | None] = mapped_column(String(120))
    received_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PurchaseOrderReceiptLine(db.Model):
    """A received quantity tied to an order line and quarantined stock batch."""

    __tablename__ = "purchase_order_receipt_lines"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "receipt_id",
            "purchase_order_line_id",
            name="uq_purchase_receipt_line_order_line",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "receipt_id"],
            ["purchase_order_receipts.company_id", "purchase_order_receipts.id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipt_lines_receipt_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "purchase_order_line_id"],
            ["purchase_order_lines.company_id", "purchase_order_lines.id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipt_lines_order_line_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="NO ACTION",
            name="fk_purchase_receipt_lines_batch_same_company",
        ),
        CheckConstraint("quantity > 0", name="purchase_receipt_line_qty_positive"),
        db.Index("ix_purchase_receipt_lines_company_receipt", "company_id", "receipt_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)


class StockBatch(db.Model):
    """A traceable stock receipt batch with an optional expiry date."""

    __tablename__ = "stock_batches"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_stock_batches_company_id_id"),
        db.UniqueConstraint(
            "company_id",
            "product_id",
            "batch_code",
            name="uq_stock_batches_company_product_code",
        ),
        db.UniqueConstraint(
            "company_id",
            "serial_reference",
            name="uq_stock_batches_company_serial_reference",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_stock_batches_product_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_stock_batches_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "consignment_agreement_id"],
            ["supplier_consignment_agreements.company_id", "supplier_consignment_agreements.id"],
            ondelete="NO ACTION",
            name="fk_stock_batches_consignment_agreement_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "received_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_stock_batches_receiver_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "verified_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_stock_batches_verifier_membership",
        ),
        CheckConstraint("length(trim(batch_code)) > 0", name="batch_code_not_empty"),
        CheckConstraint(
            "compliance_status IN ('approved', 'exception_approved', 'verified_not_required', "
            "'pending_verification', 'rejected', 'recalled')",
            name="compliance_status_supported",
        ),
        CheckConstraint(
            "authority_role IS NULL OR authority_role IN "
            "('standards_body', 'regulator', 'certification_body', "
            "'accreditation_body', 'testing_lab', 'inspection_body', 'other')",
            name="authority_role_supported",
        ),
        CheckConstraint(
            "verification_method IS NULL OR verification_method IN "
            "('official_registry', 'accreditation_scope', "
            "'issuer_confirmation', 'document_review')",
            name="verification_method_supported",
        ),
        CheckConstraint(
            "verification_source_url IS NULL OR verification_source_url LIKE 'https://%'",
            name="verification_source_https",
        ),
        CheckConstraint(
            "country_of_origin IS NULL OR (country_of_origin = upper(country_of_origin) "
            "AND length(country_of_origin) = 2)",
            name="country_of_origin_iso_code",
        ),
        db.Index(
            "ix_stock_batches_company_product_expiry", "company_id", "product_id", "expiry_date"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_code: Mapped[str] = mapped_column(String(80), nullable=False)
    serial_reference: Mapped[str | None] = mapped_column(String(160))
    expiry_date: Mapped[date | None] = mapped_column(db.Date)
    supplier_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    consignment_agreement_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    supplier_name: Mapped[str | None] = mapped_column(String(160))
    supplier_invoice_reference: Mapped[str | None] = mapped_column(String(120))
    delivery_note_reference: Mapped[str | None] = mapped_column(String(120))
    manufacturer_name: Mapped[str | None] = mapped_column(String(160))
    country_of_origin: Mapped[str | None] = mapped_column(String(2))
    compliance_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="pending_verification",
        server_default="pending_verification",
    )
    received_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    qr_code: Mapped[str | None] = mapped_column(String(500))
    authority_name: Mapped[str | None] = mapped_column(String(160))
    authority_country: Mapped[str | None] = mapped_column(String(2))
    authority_role: Mapped[str | None] = mapped_column(String(32))
    standard_reference: Mapped[str | None] = mapped_column(String(160))
    certificate_reference: Mapped[str | None] = mapped_column(String(160))
    evidence_reference: Mapped[str | None] = mapped_column(String(500))
    verification_method: Mapped[str | None] = mapped_column(String(32))
    verification_source_url: Mapped[str | None] = mapped_column(String(500))
    verification_reference: Mapped[str | None] = mapped_column(String(200))
    verified_product_identifier: Mapped[str | None] = mapped_column(String(200))
    verified_scope: Mapped[str | None] = mapped_column(String(300))
    accreditation_body_name: Mapped[str | None] = mapped_column(String(160))
    verified_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_notes: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ComplianceEvidenceFile(db.Model):
    """Encrypted, tenant-scoped certificate evidence attached to one stock batch."""

    __tablename__ = "compliance_evidence_files"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_compliance_evidence_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="NO ACTION",
            name="fk_compliance_evidence_batch_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "uploaded_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_compliance_evidence_uploader_membership",
        ),
        CheckConstraint("length(trim(original_filename)) > 0", name="filename_not_empty"),
        CheckConstraint(
            "content_type IN ('application/pdf', 'image/jpeg', 'image/png', 'image/webp')",
            name="content_type_supported",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 8388608",
            name="size_bytes_supported",
        ),
        CheckConstraint("length(sha256) = 64", name="sha256_length"),
        db.Index("ix_compliance_evidence_company_batch", "company_id", "batch_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    uploaded_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(180), nullable=False)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    encrypted_content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StockMovement(db.Model):
    """Append-only, company-scoped inventory movement ledger."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_stock_movements_product_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="NO ACTION",
            name="fk_stock_movements_batch_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "actor_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_stock_movements_actor_membership",
        ),
        CheckConstraint(
            "movement_type IN ('received', 'sold', 'returned', 'damaged', "
            "'adjustment_increase', 'adjustment_decrease', 'reserved', 'released')",
            name="movement_type_is_supported",
        ),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("length(trim(reason)) > 0", name="reason_not_empty"),
        db.Index(
            "ix_stock_movements_company_product_time", "company_id", "product_id", "created_at"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    batch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    actor_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    movement_type: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Sale(db.Model):
    """A company-scoped sales transaction."""

    __tablename__ = "sales"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_sales_company_id_id"),
        db.UniqueConstraint("company_id", "sale_number", name="uq_sales_company_sale_number"),
        db.ForeignKeyConstraint(
            ["company_id", "customer_id"],
            ["customers.company_id", "customers.id"],
            ondelete="NO ACTION",
            name="fk_sales_customer_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "salesperson_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_sales_salesperson_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_sales_creator_membership",
        ),
        CheckConstraint("length(trim(sale_number)) > 0", name="sale_number_not_empty"),
        CheckConstraint(
            "status IN ('draft', 'completed', 'void')",
            name="status_is_supported",
        ),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="currency_iso_code",
        ),
        CheckConstraint("subtotal >= 0", name="subtotal_nonnegative"),
        CheckConstraint("discount_amount >= 0", name="discount_nonnegative"),
        CheckConstraint("tax_amount >= 0", name="tax_nonnegative"),
        CheckConstraint("total_amount >= 0", name="total_nonnegative"),
        db.Index("ix_sales_company_date", "company_id", "sale_date"),
        db.Index("ix_sales_company_customer", "company_id", "customer_id"),
        db.Index("ix_sales_company_salesperson", "company_id", "salesperson_user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    sale_number: Mapped[str] = mapped_column(String(40), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    salesperson_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="draft", server_default="draft"
    )
    sale_date: Mapped[date] = mapped_column(db.Date, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="TZS", server_default="TZS"
    )
    subtotal: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    discount_amount: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    notes: Mapped[str | None] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )


class DiscountApprovalRequest(db.Model):
    """Decision history for a sale discount above its role limit."""

    __tablename__ = "discount_approval_requests"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ["company_id", "sale_id"],
            ["sales.company_id", "sales.id"],
            ondelete="CASCADE",
            name="fk_discount_approval_sale_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "requested_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_discount_approval_requester_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "approver_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_discount_approval_approver_membership",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'superseded')",
            name="status_is_supported",
        ),
        CheckConstraint(
            "requested_discount_percent > 0 AND requested_discount_percent <= 100",
            name="discount_percent_range",
        ),
        CheckConstraint("length(trim(reason)) > 0", name="reason_not_empty"),
        db.Index("ix_discount_approvals_company_status", "company_id", "status", "created_at"),
        db.Index("ix_discount_approvals_sale_created", "company_id", "sale_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    sale_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    approver_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    requested_discount_percent: Mapped[Decimal] = mapped_column(db.Numeric(5, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(1000), nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AppNotification(db.Model):
    """Tenant-scoped in-app notification visible only to its recipient."""

    __tablename__ = "app_notifications"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ["company_id", "recipient_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_app_notifications_recipient_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "related_sale_id"],
            ["sales.company_id", "sales.id"],
            ondelete="CASCADE",
            name="fk_app_notifications_sale_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "related_batch_id"],
            ["stock_batches.company_id", "stock_batches.id"],
            ondelete="CASCADE",
            name="fk_app_notifications_batch_same_company",
        ),
        db.UniqueConstraint(
            "company_id",
            "recipient_user_id",
            "dedupe_key",
            name="uq_app_notifications_recipient_dedupe",
        ),
        CheckConstraint(
            "notification_type IN ('discount_approval_requested', "
            "'discount_approval_decided', 'inventory_batch_expiring', "
            "'inventory_batch_expired')",
            name="notification_type_is_supported",
        ),
        CheckConstraint("length(trim(title)) > 0", name="title_not_empty"),
        CheckConstraint("length(trim(message)) > 0", name="message_not_empty"),
        db.Index(
            "ix_app_notifications_recipient_unread",
            "company_id",
            "recipient_user_id",
            "read_at",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    recipient_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    related_sale_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    related_batch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    dedupe_key: Mapped[str | None] = mapped_column(String(160))
    notification_type: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SaleItem(db.Model):
    """A line item with immutable product details captured at sale time."""

    __tablename__ = "sale_items"
    __table_args__ = (
        db.ForeignKeyConstraint(
            ["company_id", "sale_id"],
            ["sales.company_id", "sales.id"],
            ondelete="CASCADE",
            name="fk_sale_items_sale_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "product_id"],
            ["products.company_id", "products.id"],
            ondelete="NO ACTION",
            name="fk_sale_items_product_same_company",
        ),
        CheckConstraint("length(trim(product_name)) > 0", name="product_name_not_empty"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price >= 0", name="unit_price_nonnegative"),
        CheckConstraint("discount_amount >= 0", name="discount_nonnegative"),
        CheckConstraint("line_total >= 0", name="line_total_nonnegative"),
        db.Index("ix_sale_items_company_sale", "company_id", "sale_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
    )
    sale_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    product_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    sku_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    line_total: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Supplier(db.Model):
    """Company-scoped supplier with independent approval and licence review."""

    __tablename__ = "suppliers"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_suppliers_company_id_id"),
        db.ForeignKeyConstraint(
            ["company_id", "submitted_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_suppliers_submitter_membership",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "reviewed_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_suppliers_reviewer_membership",
        ),
        CheckConstraint(
            "status IN ('pending_review', 'approved', 'restricted', "
            "'suspended', 'rejected', 'expired')",
            name="supplier_status_supported",
        ),
        CheckConstraint(
            "length(trim(legal_name)) > 0",
            name="supplier_legal_name_not_empty",
        ),
        CheckConstraint(
            "country = upper(country) AND length(country) = 2",
            name="supplier_country_iso_code",
        ),
        CheckConstraint(
            "reviewed_by_user_id IS NULL OR reviewed_by_user_id <> submitted_by_user_id",
            name="supplier_no_self_approval",
        ),
        CheckConstraint(
            "licence_source_url IS NULL OR licence_source_url LIKE 'https://%'",
            name="supplier_licence_source_https",
        ),
        db.Index("ix_suppliers_company_status", "company_id", "status"),
        db.Index("ix_suppliers_company_licence_expiry", "company_id", "licence_valid_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="CASCADE", name="fk_suppliers_company"),
        nullable=False,
    )
    legal_name: Mapped[str] = mapped_column(String(180), nullable=False)
    registration_number: Mapped[str | None] = mapped_column(String(120))
    tax_identifier: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    address: Mapped[str | None] = mapped_column(String(500))
    contact_name: Mapped[str | None] = mapped_column(String(160))
    contact_email: Mapped[str | None] = mapped_column(String(320))
    contact_phone: Mapped[str | None] = mapped_column(String(40))
    authorised_categories: Mapped[list] = mapped_column(db.JSON, nullable=False, default=list)
    authorised_brands: Mapped[list] = mapped_column(db.JSON, nullable=False, default=list)
    authorised_territories: Mapped[list] = mapped_column(db.JSON, nullable=False, default=list)
    licence_number: Mapped[str | None] = mapped_column(String(160))
    licence_issuer: Mapped[str | None] = mapped_column(String(180))
    licence_source_url: Mapped[str | None] = mapped_column(String(500))
    licence_valid_until: Mapped[date | None] = mapped_column(db.Date)
    next_review_date: Mapped[date | None] = mapped_column(db.Date)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending_review", server_default="pending_review"
    )
    submitted_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    reviewed_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=utc_now
    )


class SupplierInvoice(db.Model):
    """Immutable supplier invoice captured against a purchase order and its receipts."""

    __tablename__ = "supplier_invoices"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "invoice_reference",
            name="uq_supplier_invoice_reference",
        ),
        db.UniqueConstraint("company_id", "id", name="uq_supplier_invoices_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "purchase_order_id"],
            ["purchase_orders.company_id", "purchase_orders.id"],
            ondelete="NO ACTION",
            name="fk_supplier_invoices_order_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_invoices_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_invoices_creator_membership",
        ),
        CheckConstraint(
            "match_status IN ('matched', 'pending_receipt', 'disputed')",
            name="supplier_invoice_match_status_supported",
        ),
        CheckConstraint(
            "length(trim(invoice_reference)) > 0", name="supplier_invoice_reference_not_empty"
        ),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="supplier_invoice_currency_iso",
        ),
        CheckConstraint(
            "subtotal >= 0 AND tax_amount >= 0 AND total_amount >= 0",
            name="supplier_invoice_amounts_nonnegative",
        ),
        db.Index("ix_supplier_invoices_company_order", "company_id", "purchase_order_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    match_status: Mapped[str] = mapped_column(String(24), nullable=False)
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierInvoiceLine(db.Model):
    """Supplier-invoiced quantity and price matched to one purchase-order line."""

    __tablename__ = "supplier_invoice_lines"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_invoice_lines_company_id"),
        db.UniqueConstraint(
            "company_id",
            "invoice_id",
            "purchase_order_line_id",
            name="uq_supplier_invoice_line_order_line",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "invoice_id"],
            ["supplier_invoices.company_id", "supplier_invoices.id"],
            ondelete="NO ACTION",
            name="fk_supplier_invoice_lines_invoice_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "purchase_order_line_id"],
            ["purchase_order_lines.company_id", "purchase_order_lines.id"],
            ondelete="NO ACTION",
            name="fk_supplier_invoice_lines_order_line_same_company",
        ),
        CheckConstraint("quantity > 0", name="supplier_invoice_line_quantity_positive"),
        CheckConstraint(
            "unit_price >= 0 AND line_total >= 0", name="supplier_invoice_line_amounts_nonnegative"
        ),
        db.Index("ix_supplier_invoice_lines_company_invoice", "company_id", "invoice_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(db.Numeric(12, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)


class SupplierCreditNote(db.Model):
    """Immutable supplier credit note against an original supplier invoice."""

    __tablename__ = "supplier_credit_notes"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "credit_reference",
            name="uq_supplier_credit_note_reference",
        ),
        db.UniqueConstraint("company_id", "id", name="uq_supplier_credit_notes_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "invoice_id"],
            ["supplier_invoices.company_id", "supplier_invoices.id"],
            ondelete="NO ACTION",
            name="fk_supplier_credit_notes_invoice_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_credit_notes_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_credit_notes_creator_membership",
        ),
        CheckConstraint(
            "reason IN ('return', 'shortage', 'pricing_adjustment', 'other')",
            name="supplier_credit_note_reason_supported",
        ),
        CheckConstraint(
            "length(trim(credit_reference)) > 0", name="supplier_credit_note_reference_not_empty"
        ),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="supplier_credit_note_currency_iso",
        ),
        CheckConstraint(
            "subtotal > 0 AND tax_amount >= 0 AND total_amount > 0",
            name="supplier_credit_note_amounts_positive",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    credit_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    credit_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierCreditNoteLine(db.Model):
    """Quantity and monetary credit allocated to one original invoice line."""

    __tablename__ = "supplier_credit_note_lines"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_credit_note_lines_company_id"),
        db.UniqueConstraint(
            "company_id",
            "credit_note_id",
            "invoice_line_id",
            name="uq_supplier_credit_note_invoice_line",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "credit_note_id"],
            ["supplier_credit_notes.company_id", "supplier_credit_notes.id"],
            ondelete="NO ACTION",
            name="fk_supplier_credit_note_lines_note_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "invoice_line_id"],
            ["supplier_invoice_lines.company_id", "supplier_invoice_lines.id"],
            ondelete="NO ACTION",
            name="fk_supplier_credit_note_lines_invoice_line_same_company",
        ),
        CheckConstraint("quantity >= 0", name="supplier_credit_note_line_quantity_nonnegative"),
        CheckConstraint("credit_amount > 0", name="supplier_credit_note_line_amount_positive"),
        db.Index("ix_supplier_credit_note_lines_company_note", "company_id", "credit_note_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    credit_note_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(db.Numeric(12, 3), nullable=False)
    credit_amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)


class ConsignmentSupplierPayment(db.Model):
    """Immutable record of a supplier payment already made, with statement allocations."""

    __tablename__ = "consignment_supplier_payments"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_consignment_supplier_payments_company_id"),
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "payment_reference",
            name="uq_consignment_supplier_payment_reference",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "agreement_id"],
            ["supplier_consignment_agreements.company_id", "supplier_consignment_agreements.id"],
            ondelete="NO ACTION",
            name="fk_consignment_supplier_payments_agreement",
        ),
        db.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_consignment_supplier_payments_supplier",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_consignment_supplier_payments_creator",
        ),
        CheckConstraint("amount > 0", name="consignment_supplier_payment_amount_positive"),
        CheckConstraint(
            "length(trim(payment_reference)) > 0",
            name="consignment_supplier_payment_reference_not_empty",
        ),
        CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name="consignment_supplier_payment_currency_iso",
        ),
        CheckConstraint(
            "length(trim(payment_method)) > 0", name="consignment_supplier_payment_method_not_empty"
        ),
        db.Index(
            "ix_consignment_supplier_payments_company_agreement_date",
            "company_id",
            "agreement_id",
            "payment_date",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    agreement_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(40), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    evidence_reference: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(String(1000))
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ConsignmentSupplierPaymentAllocation(db.Model):
    """Immutable positive allocation from one payment to one approved statement."""

    __tablename__ = "consignment_supplier_payment_allocations"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id", "id", name="uq_consignment_supplier_payment_allocations_company_id"
        ),
        db.UniqueConstraint(
            "company_id",
            "payment_id",
            "statement_id",
            name="uq_consignment_payment_allocation_statement",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "payment_id"],
            ["consignment_supplier_payments.company_id", "consignment_supplier_payments.id"],
            ondelete="NO ACTION",
            name="fk_consignment_payment_allocations_payment",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            ondelete="NO ACTION",
            name="fk_consignment_payment_allocations_statement",
        ),
        db.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="CASCADE"),
        CheckConstraint("amount > 0", name="consignment_payment_allocation_positive"),
        db.Index(
            "ix_consignment_payment_allocations_company_statement", "company_id", "statement_id"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    statement_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierBeneficiary(db.Model):
    """Company-owned supplier bank or mobile-money destination; sensitive data is not stored."""

    __tablename__ = "supplier_beneficiaries"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_beneficiaries_company_id"),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_beneficiaries_supplier",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_beneficiaries_creator",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "verified_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_beneficiaries_verifier",
        ),
        CheckConstraint(
            "channel IN ('bank_transfer', 'mobile_money')", name="supplier_beneficiary_channel"
        ),
        CheckConstraint(
            "status IN ('pending_verification', 'verified', 'inactive')",
            name="supplier_beneficiary_status",
        ),
        CheckConstraint(
            "verified_by_user_id IS NULL OR verified_by_user_id <> created_by_user_id",
            name="supplier_beneficiary_no_self_verify",
        ),
        CheckConstraint(
            "length(trim(provider_name)) > 0 AND length(trim(beneficiary_name)) > 0",
            name="supplier_beneficiary_names",
        ),
        CheckConstraint(
            "length(trim(destination_masked)) > 0", name="supplier_beneficiary_masked_destination"
        ),
        db.Index("ix_supplier_beneficiaries_company_supplier", "company_id", "supplier_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(80), nullable=False)
    beneficiary_name: Mapped[str] = mapped_column(String(160), nullable=False)
    destination_masked: Mapped[str] = mapped_column(String(160), nullable=False)
    destination_token: Mapped[str | None] = mapped_column(String(255))
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="TZS", server_default="TZS"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="pending_verification",
        server_default="pending_verification",
    )
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    verified_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierPayoutInstruction(db.Model):
    """Maker-checker payout request; simulation is explicitly not a real transfer."""

    __tablename__ = "supplier_payout_instructions"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_payouts_company_id"),
        db.UniqueConstraint("company_id", "idempotency_key", name="uq_supplier_payout_idempotency"),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payouts_supplier",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "beneficiary_id"],
            ["supplier_beneficiaries.company_id", "supplier_beneficiaries.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payouts_beneficiary",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_payouts_creator",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "approved_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_payouts_approver",
        ),
        CheckConstraint("amount > 0", name="supplier_payout_amount_positive"),
        CheckConstraint(
            "status IN ('pending_approval', 'approved', 'simulated_success', 'cancelled')",
            name="supplier_payout_status",
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3", name="supplier_payout_currency"
        ),
        CheckConstraint(
            "approved_by_user_id IS NULL OR approved_by_user_id <> created_by_user_id",
            name="supplier_payout_no_self_approval",
        ),
        CheckConstraint(
            "(status IN ('pending_approval', 'cancelled') AND approved_by_user_id IS NULL) OR (status IN ('approved', 'simulated_success') AND approved_by_user_id IS NOT NULL)",  # noqa: E501
            name="supplier_payout_approval_consistent",
        ),
        db.Index(
            "ix_supplier_payouts_company_supplier_date", "company_id", "supplier_id", "created_at"
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    beneficiary_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    purpose_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending_approval", server_default="pending_approval"
    )
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    approved_by_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_transaction_id: Mapped[str | None] = mapped_column(String(160))
    simulated: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierPayment(db.Model):
    """Record an actual supplier payment entered by an authorised company user."""

    __tablename__ = "supplier_payments"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_payments_company_id"),
        db.UniqueConstraint(
            "company_id",
            "supplier_id",
            "payment_reference",
            name="uq_supplier_payment_reference",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "supplier_id"],
            ["suppliers.company_id", "suppliers.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payments_supplier_same_company",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "created_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            ondelete="NO ACTION",
            name="fk_supplier_payments_creator_membership",
        ),
        CheckConstraint("amount > 0", name="supplier_payment_amount_positive"),
        CheckConstraint(
            "length(trim(payment_reference)) > 0", name="supplier_payment_reference_not_empty"
        ),
        CheckConstraint(
            "length(trim(payment_method)) > 0", name="supplier_payment_method_not_empty"
        ),
        CheckConstraint(
            "currency = upper(currency) AND length(currency) = 3",
            name="supplier_payment_currency_iso",
        ),
        db.Index(
            "ix_supplier_payments_company_supplier_date",
            "company_id",
            "supplier_id",
            "payment_date",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(40), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    evidence_reference: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(String(1000))
    created_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierPaymentAllocation(db.Model):
    """Immutable allocation to exactly one invoice or consignment statement."""

    __tablename__ = "supplier_payment_allocations"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_payment_allocations_company_id"),
        db.UniqueConstraint(
            "company_id",
            "payment_id",
            "invoice_id",
            name="uq_supplier_payment_allocation_invoice",
        ),
        db.UniqueConstraint(
            "company_id",
            "payment_id",
            "statement_id",
            name="uq_supplier_payment_allocation_statement",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "payment_id"],
            ["supplier_payments.company_id", "supplier_payments.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payment_allocations_payment",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "invoice_id"],
            ["supplier_invoices.company_id", "supplier_invoices.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payment_allocations_invoice",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            ondelete="NO ACTION",
            name="fk_supplier_payment_allocations_statement",
        ),
        CheckConstraint("amount > 0", name="supplier_payment_allocation_positive"),
        CheckConstraint(
            "(invoice_id IS NOT NULL AND statement_id IS NULL) OR "
            "(invoice_id IS NULL AND statement_id IS NOT NULL)",
            name="supplier_payment_allocation_one_source",
        ),
        db.Index("ix_supplier_payment_allocations_company_invoice", "company_id", "invoice_id"),
        db.Index("ix_supplier_payment_allocations_company_statement", "company_id", "statement_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payment_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    statement_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SupplierPayoutAllocation(db.Model):
    """Temporary reservation of a payable source for a pending payout instruction."""

    __tablename__ = "supplier_payout_allocations"
    __table_args__ = (
        db.UniqueConstraint("company_id", "id", name="uq_supplier_payout_allocations_company_id"),
        db.UniqueConstraint(
            "company_id",
            "payout_id",
            "invoice_id",
            name="uq_supplier_payout_allocation_invoice",
        ),
        db.UniqueConstraint(
            "company_id",
            "payout_id",
            "statement_id",
            name="uq_supplier_payout_allocation_statement",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "payout_id"],
            ["supplier_payout_instructions.company_id", "supplier_payout_instructions.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payout_allocations_payout",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "invoice_id"],
            ["supplier_invoices.company_id", "supplier_invoices.id"],
            ondelete="NO ACTION",
            name="fk_supplier_payout_allocations_invoice",
        ),
        db.ForeignKeyConstraint(
            ["company_id", "statement_id"],
            [
                "consignment_settlement_statements.company_id",
                "consignment_settlement_statements.id",
            ],
            ondelete="NO ACTION",
            name="fk_supplier_payout_allocations_statement",
        ),
        CheckConstraint("amount > 0", name="supplier_payout_allocation_positive"),
        CheckConstraint(
            "(invoice_id IS NOT NULL AND statement_id IS NULL) OR "
            "(invoice_id IS NULL AND statement_id IS NOT NULL)",
            name="supplier_payout_allocation_one_source",
        ),
        db.Index("ix_supplier_payout_allocations_company_invoice", "company_id", "invoice_id"),
        db.Index("ix_supplier_payout_allocations_company_statement", "company_id", "statement_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    payout_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    statement_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    amount: Mapped[Decimal] = mapped_column(db.Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
