"""Enforce one unconsumed email-verification token per account.

Revision ID: 0025_email_verify_one_active
Revises: 0024_platform_owner
"""

# ruff: noqa: I001
from alembic import op
import sqlalchemy as sa


revision = "0025_email_verify_one_active"
down_revision = "0024_platform_owner"
branch_labels = None
depends_on = None


def upgrade():
    # Preserve only the newest outstanding link before adding the invariant.
    op.execute(
        """
        WITH ranked AS (
            SELECT
                id,
                row_number() OVER (
                    PARTITION BY user_id
                    ORDER BY created_at DESC, id DESC
                ) AS position
            FROM email_verification_tokens
            WHERE consumed_at IS NULL
        )
        DELETE FROM email_verification_tokens AS tokens
        USING ranked
        WHERE tokens.id = ranked.id
          AND ranked.position > 1
        """
    )
    op.create_index(
        "uq_email_verification_tokens_one_unconsumed_per_user",
        "email_verification_tokens",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL"),
        sqlite_where=sa.text("consumed_at IS NULL"),
    )


def downgrade():
    op.drop_index(
        "uq_email_verification_tokens_one_unconsumed_per_user",
        table_name="email_verification_tokens",
    )
